# Speedtest Server - Home Assistant Add-on Repository

This repository turns the standalone `speedtest_server` Python app into a
**Home Assistant Add-on** that runs in its own Docker container, managed by
the HA Supervisor.

> Note - HACS vs. Add-ons
>
> [HACS](https://hacs.xyz) distributes **custom integrations, themes and
> Lovelace cards** that run *inside* Home Assistant.
> What you have here is a **Docker-based add-on**, which is a separate
> mechanism. It is installed via **Settings → Add-ons → Add-on Store → ⋮ →
> Repositories**, not via HACS. The instructions below describe the correct
> install path.

## Install

1. Open Home Assistant.
2. Go to **Settings → Add-ons → Add-on Store**.
3. Click the **⋮** menu in the top right corner → **Repositories**.
4. Paste this repository's URL, e.g.
   `https://github.com/YOUR_GITHUB_USER/ha-addon-speedtest-server`,
   and click **Add**.
5. Close the dialog, scroll down. You should now see a section
   **"Speedtest Server Add-on Repository"** with the **Speedtest Server**
   add-on.
6. Click it → **Install** → wait for the build to finish.
7. (Optional) On the **Configuration** tab, change `port`, `max_upload`, etc.
8. On the **Info** tab, enable **"Show in sidebar"** and click **Start**.

## Usage

- **From HA** - click the new **Speedtest** entry in the sidebar (Ingress).
- **From any device on your LAN** - open
  `http://<your-ha-ip>:8080/`. This is the recommended way to get a realistic
  measurement because it bypasses the HA proxy.

See `speedtest_server/DOCS.md` for full configuration details.

## Repository layout

```
.
├── README.md                       <- you are here
├── repository.yaml                 <- declares this as an HA add-on repository
└── speedtest_server/               <- the add-on itself (slug = folder name)
    ├── config.yaml                 <- HA add-on manifest
    ├── build.yaml                  <- base-image selection per architecture
    ├── Dockerfile                  <- container build instructions
    ├── run.sh                      <- entrypoint (bashio)
    ├── DOCS.md                     <- shown in the add-on UI
    ├── CHANGELOG.md
    └── app/                        <- application code copied into the image
        ├── addon_main.py           <- dual-port entrypoint (ingress + direct)
        └── speedtest_server/       <- original Python package
            ├── __init__.py
            ├── __main__.py
            ├── server.py
            └── static/
                └── index.html
```

2. Users can now install it by adding the repo URL in HA as described above.

## License

MIT - see `LICENSE`.
