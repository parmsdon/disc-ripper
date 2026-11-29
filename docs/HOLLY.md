# Holly Container Runbook

Holly runs two Docker containers — Samba and Plex — managed by `deploy/holly/holly.sh`.

## Environments

| | Dev | Prod |
|---|---|---|
| Samba IP | 192.168.0.240 | 192.168.0.230 |
| Plex IP | 192.168.0.241 | 192.168.0.231 |
| Library path | `/data1/datastoredev/library` | `/data2/datastore/library` |
| Plex config | `/data3/projects/ripperdev/config` | `/data3/projects/ripper/config` |
| Samba NetBIOS name | `discripperdev` | `discripper` |
| Plex server name | Discripper Dev | DiscRipper |
| Restart policy | `no` | `unless-stopped` |

## First-time prod setup

**1. Create config and env files on holly**

```bash
mkdir -p /data3/projects/ripper/config
cp deploy/holly/holly.env.prod.example deploy/holly/holly.env.prod
# Edit holly.env.prod — values should already be correct for prod; check LIBRARY_PATH
cp deploy/holly/holly.secrets.prod.example deploy/holly/holly.secrets.prod
chmod 600 deploy/holly/holly.secrets.prod
```

**2. Set the Samba password**

Edit `deploy/holly/holly.secrets.prod` and replace `changeme` with the real password:

```
ACCOUNT_discripper=yourpassword
```

**3. Get a Plex claim token (do this immediately before starting)**

The token expires in approximately 4 minutes and is single-use — get it at
`https://www.plex.tv/claim/`, paste it into `holly.env.prod` as `PLEX_CLAIM=claim-xxxxxxx`,
then run `./holly.sh prod up` within that window.

Leave `PLEX_CLAIM=` blank on all subsequent starts; the container ignores it once the server
is already registered.

**4. Pull images and start**

```bash
cd deploy/holly
./holly.sh prod pull
./holly.sh prod up
```

After `up`, browse to `http://192.168.0.231:32400/web` to complete Plex setup and add libraries.

## Adding Plex libraries

Paths inside the container:

| Share | Container path |
|---|---|
| DVD (Plex-ready) | `/data/plex` |

Add a new library in Plex → Libraries → Add Library → Movies (or TV Shows) → Browse for media folder → `/data/plex`.

## Post-setup Plex configuration

After the server is registered and libraries are added, apply these settings in the Plex web UI:

- **Settings → Network → Custom server access URLs**: set to `http://<plex ip>:32400/` (e.g. `http://192.168.0.231:32400/` for prod). Required for the Xbox app — without it Plex advertises only the relay address and the Xbox cannot connect directly.
- **Settings → Library → Automatically empty trash after every scan**: **disable**. With this on, Plex permanently removes items whenever a scan finds them missing — a library regeneration that momentarily empties a section will delete your entire watch history and metadata for that section.

## Common commands

```bash
./holly.sh prod status            # check container states
./holly.sh prod logs              # tail both containers (last 50 lines each)
./holly.sh prod logs plex         # follow Plex log only
./holly.sh prod logs samba        # follow Samba log only
./holly.sh prod down              # stop and remove both containers
./holly.sh prod restart           # down then up
```

Dev uses the same commands with `dev` in place of `prod`.

## Stopping dev containers if needed

If dev and prod are both running and you need to free an IP or port:

```bash
./holly.sh dev down
```

Dev containers use `restart=no` so they will not come back after a Docker or host restart unless you run `up` again.

## Samba password

The Samba password is stored in `holly.secrets.prod` (prod) or `holly.secrets` / `holly.secrets.dev`
(dev). It is passed to the container via `--env-file` and never appears in `docker inspect` output.

To change the password: edit the secrets file, then `./holly.sh prod restart`.

## Library folder rule

**Never remove or recreate `library/` or its section subfolders** (`dvd/iso`, `dvd/plex`, `dvd/iphone`, `cd/flac`, `cd/mp3`). Both the Samba and Plex containers bind-mount these directories. Deleting and recreating a mount point leaves the container attached to the old inode — the container will serve stale or empty content until it is restarted.

To wipe library content (e.g. for a dev reset): **empty the contents** of each section folder (delete files and per-title/artist/album subfolders inside it) but leave the folders themselves intact.

## LAN access — PLEX_ALLOWED_NETWORKS

`PLEX_ALLOWED_NETWORKS` in the env file lists the CIDR ranges allowed to access Plex without authentication. This is **required** for LAN clients such as the Xbox app to reach the server without being redirected to sign in.

Set it to your LAN subnet (e.g. `192.168.0.0/24`). Multiple ranges are comma-separated.

`holly.env.example` and `holly.env.prod.example` both include this variable with a `192.168.0.0/24` placeholder — update the value if your network uses a different subnet.
