# Geoserver

This is a build of Geoserver that is based on [the official Geoserver Docker repo](https://github.com/geoserver/docker). It provides the following additions:

- Running as a non-root user
- Builds for multiple architectures: linux/amd64 and linux/arm64/v8
- Includes the [Cloud Optimized GeoTIFF (COG)](https://docs.geoserver.org/main/en/user/community/cog/index.html) + [OpenID Connect plugin](https://docs.geoserver.org/stable/en/user/extensions/oidc/)


## Getting started

Build and start the services:

```bash
docker compose build
docker compose up
```

Navigate to:
- http://localhost:8080/geoserver/

Login credentials:
- Username: `admin`
- Password: `geoserver`


## Enable OpenID Connect

### Migrate a GeoServer 2 filter to GeoServer 3

GeoServer 3 replaces the GeoServer 2 OpenID Connect plugin with a new plugin.
Your old authentication settings are not migrated automatically. This image
includes a script to help you migrate them while keeping the filter name `oidc`.

Before you begin:

- Make sure you can still log in with a local username and password.
- Keep your existing `oidc` filter configuration and authentication settings
  from GeoServer 2. Only the filter name `oidc` is supported.
- No temporary filter is needed: the script creates the new plugin configuration
  directly from your old settings.
- Register the new callback URL with your identity provider. For local Dex, use
  `http://localhost:8080/geoserver/web/login/oauth2/code/oidc__oidc`.
  For another deployment, replace `http://localhost:8080/geoserver` with your
  public GeoServer URL.

Build the image if you have not already included the script:

```bash
docker compose build geoserver
docker compose up -d geoserver
```

The script applies the changes immediately
after validating your settings and creating a backup:

```bash
docker compose stop geoserver
docker compose run --rm --no-deps --entrypoint python3 geoserver /opt/migrate_oidc.py
```

After the migration succeeds, start GeoServer again and test your OpenID Connect
login:

```bash
docker compose start geoserver
```

The script copies your old settings, including credentials, scopes and role
settings, into the new plugin. Your filter keeps the name `oidc`, and your
authentication chains and local username/password authentication are preserved.
If a setting cannot be migrated, the script reports an error rather than
silently dropping it.

#### Backups and recovery

The script prints the backup location before reporting success. Backups are
stored in the GeoServer data directory under
`security/oidc-migration-backups/<timestamp>/`. Keep them private: they contain
your credentials.

If you need to undo the migration, keep GeoServer stopped, restore the backup's
`config.xml` to `security/` and its filter directories to `security/filter/`,
then start GeoServer again.

If you previously ran a migration that removed the old `oidc` directory or its
authentication chain references, restore the original `oidc` directory and
`security/config.xml` from the backup with GeoServer stopped before using this
script. If a temporary filter from an earlier migration still exists, it is not
changed by this script.

### Manual configuration

Use the following steps to configure OpenID Connect:

1. Login with admin / geoserver
2. Go to "Authentication"
3. Add a new Authentication filter "oidc" of type OpenID Connect
4. Enter the name "oidc"
5. Use http://dex:6556/ as "Discovery document" and click "Discover"
6. Uncheck "Force Access Token URI HTTPS Secured Protocol" and "Force User Authorization URI HTTPS Secured Protocol"
7. Replace http://localhost:6556 with http://dex:6556 for the Access Token URI, Check Token Endpoint URL and JSON Web Key set URI
8. Set "Logout URI" to http://localhost:8080/geoserver/
9. Set "Client ID" to geoserver
10. Set "Client Secret" to somethingsecret
11. Set "Response Mode" to query
12. Check "Send Client Secret in Token Request"
13. Set "Validation Method" to "Role service" and choose the role "Default"
14. Click "Save"
15. Add the oidc authentication filter to the web, rest and default request filters
16. Click "Save" on the authentication page again
