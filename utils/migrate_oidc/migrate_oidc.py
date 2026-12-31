#!/usr/bin/env python3
"""Migrate the GeoServer 2 oidc filter in place to the GeoServer 3 plugin."""

import argparse
import copy
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import tempfile
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET


FIELD_MAP = {
    "roleSource": "roleSource",
    "roleServiceName": "roleServiceName",
    "userGroupServiceName": "userGroupServiceName",
    "rolesHeaderAttribute": "rolesHeaderAttribute",
    "roleConverterName": "roleConverterName",
    "cliendId": "oidcClientId",
    "clientSecret": "oidcClientSecret",
    "accessTokenUri": "oidcTokenUri",
    "userAuthorizationUri": "oidcAuthorizationUri",
    "checkTokenEndpointUrl": "oidcUserInfoUri",
    "introspectionEndpointUrl": "oidcIntrospectionUrl",
    "logoutUri": "oidcLogoutUri",
    "scopes": "oidcScopes",
    "enableRedirectAuthenticationEntryPoint": "enableRedirectAuthenticationEntryPoint",
    "forceAccessTokenUriHttps": "oidcForceTokenUriHttps",
    "forceUserAuthorizationUriHttps": "oidcForceAuthorizationUriHttps",
    "allowUnSecureLogging": "oidcAllowUnSecureLogging",
    "principalKey": "oidcUserNameAttribute",
    "jwkURI": "oidcJwkSetUri",
    "responseMode": "oidcResponseMode",
    "sendClientSecret": "oidcAuthenticationMethodPostSecret",
    "allowBearerTokens": "enableResourceServerMode",
    "usePKCE": "oidcUsePKCE",
    "tokenRolesClaim": "tokenRolesClaim",
}
REMOVED_FIELDS = {
    "id", "name", "className", "redirectUri", "loginEndpoint", "logoutEndpoint",
    "postLogoutRedirectUri", "cacheAuthentication",
}
NEW_CLASS = "org.geoserver.security.oauth2.login.GeoServerOAuth2LoginAuthenticationFilter"


def replace_field(root: ET.Element, field: ET.Element) -> None:
    current = root.find(field.tag)
    if current is None:
        root.append(field)
    else:
        index = list(root).index(current)
        root.remove(current)
        root.insert(index, field)


def convert_filter(old: ET.Element) -> ET.Element:
    if old.tag != "openIdConnectAuthentication":
        raise ValueError("Source is not a legacy OpenID Connect filter.")
    if old.findtext("name") != "oidc":
        raise ValueError("Only a filter named oidc is supported.")
    unknown = {node.tag for node in old} - FIELD_MAP.keys() - REMOVED_FIELDS - {"enforceTokenValidation"}
    if unknown:
        raise ValueError("Unmapped legacy fields: " + ", ".join(sorted(unknown)))
    if old.findtext("cacheAuthentication", "false") != "false":
        raise ValueError("Legacy authentication caching has no equivalent; disable it before migration.")
    for field in ("cliendId", "accessTokenUri", "userAuthorizationUri", "principalKey", "redirectUri"):
        if not (old.findtext(field) or "").strip():
            raise ValueError("Missing required legacy field: " + field)
    base_url = old.findtext("redirectUri").strip().rstrip("/")
    url = urlsplit(base_url)
    if url.scheme not in {"http", "https"} or not url.netloc or url.username or url.password or url.query or url.fragment:
        raise ValueError("Legacy redirectUri must be the public GeoServer base URL.")
    result = ET.Element("oauth2LoginAuthentication")
    for field in ("id", "name"):
        node = old.find(field)
        if node is not None:
            replace_field(result, copy.deepcopy(node))
    settings = {
        "className": NEW_CLASS,
        "baseRedirectUri": base_url + "/",
        "oidcRedirectUri": base_url + "/web/login/oauth2/code/oidc__oidc",
        "postLogoutRedirectUri": base_url + "/web/",
        "oidcEnabled": "true",
        "googleEnabled": "false",
        "gitHubEnabled": "false",
        "msEnabled": "false",
        "oidcScopes": "openid",
        "oidcForceAuthorizationUriHttps": "true",
        "oidcForceTokenUriHttps": "true",
        "oidcUsePKCE": "false",
        "oidcAuthenticationMethodPostSecret": "false",
        "oidcAllowUnSecureLogging": "false",
        "enableResourceServerMode": "true",
        "validateTokenAudience": "false",
        "validateTokenAudienceClaimName": "aud",
    }
    for field, value in settings.items():
        ET.SubElement(result, field).text = value
    for node in old:
        if node.tag in FIELD_MAP:
            mapped = copy.deepcopy(node)
            mapped.tag = FIELD_MAP[node.tag]
            replace_field(result, mapped)
    validation = old.findtext("enforceTokenValidation", "true")
    if validation not in {"true", "false"}:
        raise ValueError("enforceTokenValidation must be true or false.")
    replace_field(result, ET.Element("disableSignatureValidation"))
    result.find("disableSignatureValidation").text = "false" if validation == "true" else "true"
    return result


def xml_bytes(root: ET.Element) -> bytes:
    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"


def atomic_write(path: Path, content: bytes) -> None:
    mode = path.stat().st_mode & 0o777
    fd, temporary = tempfile.mkstemp(prefix=".oidc-migration-", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if temporary_path.stat().st_mode & 0o777 != mode:
            temporary_path.chmod(mode)
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)


def backup_tree(source: Path, destination: Path) -> None:
    destination.mkdir()
    for entry in source.iterdir():
        target = destination / entry.name
        if entry.is_dir():
            backup_tree(entry, target)
        else:
            shutil.copyfile(entry, target)


def migrate(data_dir: Path) -> None:
    security = data_dir / "security"
    source_dir = security / "filter" / "oidc"
    source_path = source_dir / "config.xml"
    config_path = security / "config.xml"
    old = ET.parse(source_path).getroot()
    converted = convert_filter(old)
    config = ET.parse(config_path).getroot()
    chains = config.find("filterChain")
    if chains is None:
        raise ValueError("Missing global authentication filter chains.")
    attached = False
    for chain in chains:
        if any(node.text == "oidc" for node in chain.findall("filter")):
            if chain.get("disabled", "false") != "false":
                raise ValueError("oidc is attached to a disabled chain; enable that chain explicitly.")
            attached = True
    if not attached:
        raise ValueError("No authentication chain references oidc. Restore the original security/config.xml before migrating.")
    print("Migrate oidc in place to the new plugin; authentication chains are unchanged.")
    print("Copy legacy scopes, credentials, role settings, endpoints and authentication flags.")
    print("Your identity provider must allow this callback:")
    print(converted.findtext("oidcRedirectUri"))
    print("GeoServer 3 computes the post-logout redirect from its public URL.")
    print("Legacy login/logout paths are replaced by GeoServer 3 endpoints; caching is not migrated.")
    backup = security / "oidc-migration-backups" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup.mkdir(parents=True, mode=0o700)
    (backup / "filter").mkdir()
    backup_tree(source_dir, backup / "filter" / "oidc")
    shutil.copyfile(config_path, backup / "config.xml")
    print(f"Backup: {backup}")
    atomic_write(source_path, xml_bytes(converted))
    print("Migration saved under oidc.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-dir", type=Path,
        default=Path(os.environ.get("GEOSERVER_DATA_DIR", "/opt/geoserver_data")),
        help="Defaults to GEOSERVER_DATA_DIR or /opt/geoserver_data.",
    )
    args = parser.parse_args()
    try:
        migrate(args.data_dir)
    except (OSError, ValueError, ET.ParseError) as error:
        parser.exit(1, f"Migration error: {error}\n")


if __name__ == "__main__":
    main()
