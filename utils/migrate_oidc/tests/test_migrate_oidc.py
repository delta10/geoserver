from pathlib import Path
import errno
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from migrate_oidc import NEW_CLASS, atomic_write, convert_filter, migrate


def legacy() -> ET.Element:
    return ET.fromstring("""
        <openIdConnectAuthentication>
          <id>legacy-id</id><name>oidc</name><cliendId>example-client</cliendId>
          <clientSecret>example-secret</clientSecret>
          <accessTokenUri>http://dex:6556/token</accessTokenUri>
          <userAuthorizationUri>http://localhost:6556/auth</userAuthorizationUri>
          <principalKey>email</principalKey><scopes>openid email profile</scopes>
          <redirectUri>http://localhost:8080/geoserver/</redirectUri>
          <roleSource class="role-enum">RoleService</roleSource>
          <roleServiceName>default</roleServiceName>
          <sendClientSecret>false</sendClientSecret>
          <enforceTokenValidation>true</enforceTokenValidation>
          <allowBearerTokens>true</allowBearerTokens>
        </openIdConnectAuthentication>
    """)


class MigrationTests(unittest.TestCase):
    def test_atomic_write_skips_chmod_when_mode_already_matches(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "config.xml"
            path.write_bytes(b"old")
            path.chmod(0o600)
            with patch.object(Path, "chmod", side_effect=PermissionError(errno.EPERM, "Operation not permitted")):
                atomic_write(path, b"new")
            self.assertEqual(path.read_bytes(), b"new")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_atomic_write_fails_without_replacing_if_mode_cannot_be_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "config.xml"
            path.write_bytes(b"old")
            path.chmod(0o640)
            with patch.object(Path, "chmod", side_effect=PermissionError(errno.EPERM, "Operation not permitted")):
                with self.assertRaises(PermissionError):
                    atomic_write(path, b"new")
            self.assertEqual(path.read_bytes(), b"old")
            self.assertEqual(path.stat().st_mode & 0o777, 0o640)

    def test_maps_settings_and_preserves_legacy_identity_with_new_callback(self) -> None:
        new = convert_filter(legacy())
        self.assertEqual(new.findtext("oidcClientId"), "example-client")
        self.assertEqual(new.findtext("oidcClientSecret"), "example-secret")
        self.assertEqual(new.findtext("oidcScopes"), "openid email profile")
        self.assertEqual(new.findtext("oidcTokenUri"), "http://dex:6556/token")
        self.assertEqual(new.findtext("oidcAuthenticationMethodPostSecret"), "false")
        self.assertEqual(new.findtext("enableResourceServerMode"), "true")
        self.assertEqual(new.findtext("disableSignatureValidation"), "false")
        self.assertEqual(new.find("roleSource").attrib, {"class": "role-enum"})
        self.assertEqual(new.tag, "oauth2LoginAuthentication")
        self.assertEqual(new.findtext("className"), NEW_CLASS)
        self.assertEqual(new.findtext("id"), "legacy-id")
        self.assertEqual(new.findtext("name"), "oidc")
        self.assertEqual(new.findtext("oidcRedirectUri"), "http://localhost:8080/geoserver/web/login/oauth2/code/oidc__oidc")
        self.assertEqual(new.findtext("postLogoutRedirectUri"), "http://localhost:8080/geoserver/web/")
        self.assertEqual(new.findtext("oidcEnabled"), "true")
        self.assertIsNone(new.find("oidcDiscoveryUri"))
        old = legacy()
        old.find("enforceTokenValidation").text = "false"
        self.assertEqual(convert_filter(old).findtext("disableSignatureValidation"), "true")

    def test_rejects_unknown_fields_and_unsupported_caching(self) -> None:
        for name, text in [("unexpectedSetting", "x"), ("cacheAuthentication", "true")]:
            with self.subTest(name=name):
                old = legacy()
                ET.SubElement(old, name).text = text
                with self.assertRaises(ValueError):
                    convert_filter(old)

    def test_rejects_other_names_and_invalid_base_urls(self) -> None:
        for field, value in [
            ("name", "another-filter"),
            ("redirectUri", ""),
            ("redirectUri", "http://localhost/geoserver/?token=secret"),
        ]:
            with self.subTest(field=field, value=value):
                old = legacy()
                old.find(field).text = value
                with self.assertRaises(ValueError):
                    convert_filter(old)

    def test_cli_migrates_immediately_and_preserves_password_login(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary)
            security = data / "security"
            source = security / "filter/oidc/config.xml"
            source.parent.mkdir(parents=True)
            source.write_bytes(ET.tostring(legacy()))
            config = security / "config.xml"
            config.write_text("""
                <security><filterChain>
                  <filters name="web" disabled="false">
                    <filter>rememberme</filter><filter>oidc</filter>
                    <filter>form</filter><filter>anonymous</filter>
                  </filters>
                  <filters name="rest"><filter>basic</filter><filter>anonymous</filter></filters>
                </filterChain></security>
            """)
            original_source, original_config = source.read_bytes(), config.read_bytes()
            script = Path(__file__).resolve().parents[1] / "migrate_oidc.py"
            result = subprocess.run(
                [sys.executable, str(script)],
                env={**os.environ, "GEOSERVER_DATA_DIR": str(data)},
                capture_output=True, text=True, check=True,
            )
            self.assertIn("Migration saved under oidc.", result.stdout)
            backup = next((security / "oidc-migration-backups").iterdir())
            self.assertEqual((backup / "config.xml").read_bytes(), original_config)
            self.assertEqual((backup / "filter/oidc/config.xml").read_bytes(), original_source)
            self.assertEqual(ET.parse(source).getroot().tag, "oauth2LoginAuthentication")
            self.assertEqual(ET.parse(source).getroot().findtext("name"), "oidc")
            self.assertEqual(config.read_bytes(), original_config)
            chains = ET.parse(config).getroot().find("filterChain")
            self.assertEqual([n.text for n in chains[0]], ["rememberme", "oidc", "form", "anonymous"])
            self.assertEqual([n.text for n in chains[1]], ["basic", "anonymous"])

    def test_rejects_missing_or_disabled_oidc_chain_without_changes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary)
            security = data / "security"
            source = security / "filter/oidc/config.xml"
            source.parent.mkdir(parents=True)
            original = ET.tostring(legacy())
            source.write_bytes(original)
            config = security / "config.xml"
            for chain in [
                '<filters name="web"><filter>form</filter></filters>',
                '<filters name="web" disabled="true"><filter>oidc</filter></filters>',
            ]:
                with self.subTest(chain=chain):
                    config.write_text("<security><filterChain>" + chain + "</filterChain></security>")
                    with self.assertRaises(ValueError):
                        migrate(data)
                    self.assertEqual(source.read_bytes(), original)
                    self.assertFalse((security / "oidc-migration-backups").exists())

    def test_backup_copies_contents_when_metadata_operations_are_denied(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary)
            security = data / "security"
            source = security / "filter/oidc/config.xml"
            source.parent.mkdir(parents=True)
            original = ET.tostring(legacy())
            source.write_bytes(original)
            nested = source.parent / "nested" / "data"
            nested.parent.mkdir()
            nested.write_bytes(b"backup data")
            config = security / "config.xml"
            original_config = b'<security><filterChain><filters><filter>oidc</filter></filters></filterChain></security>'
            config.write_bytes(original_config)
            with patch("shutil.copystat", side_effect=PermissionError(errno.EPERM, "Operation not permitted")):
                migrate(data)
            backup = next((security / "oidc-migration-backups").iterdir())
            self.assertEqual((backup / "filter/oidc/config.xml").read_bytes(), original)
            self.assertEqual((backup / "filter/oidc/nested/data").read_bytes(), b"backup data")
            self.assertEqual((backup / "config.xml").read_bytes(), original_config)
            self.assertEqual(backup.stat().st_mode & 0o777, 0o700)
            self.assertEqual(ET.parse(source).getroot().tag, "oauth2LoginAuthentication")

    def test_backup_copy_failure_does_not_modify_source(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary)
            security = data / "security"
            source = security / "filter/oidc/config.xml"
            source.parent.mkdir(parents=True)
            original = ET.tostring(legacy())
            source.write_bytes(original)
            (security / "config.xml").write_text(
                '<security><filterChain><filters><filter>oidc</filter></filters></filterChain></security>'
            )
            with patch("shutil.copyfile", side_effect=PermissionError(errno.EACCES, "Permission denied")):
                with self.assertRaises(PermissionError):
                    migrate(data)
            self.assertEqual(source.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
