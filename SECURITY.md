# Security

This server runs on your computer, next to Bambu Studio, with the permissions of the MCP client that starts it.
Here is everything it touches.

## Your printer

- **Read only in cloud mode.** `printer_status` opens one MQTT connection over TLS (port 8883) on your local
  network, sends a single `pushall` request and closes. `printer_camera` reads one picture (port 6000, or 322 on H2C and P2S) and
  `printer_files` / `download_printer_file` read the SD card over FTPS (port 990), all with the LAN access code.
- **Changes only after a confirmation code.** `delete_printer_files` deletes files on the SD card, and, on printers in
  LAN-only + Developer Mode, `send_to_printer(via='lan')` starts a print, `skip_objects` skips objects and
  `ams_load` / `ams_unload` move filament. Each first answers what it would do and a code tied to exactly that; it
  acts only when called again with the code. A printer in cloud mode refuses the Developer Mode commands.
- **Off in prepare-only mode.** With `UBMCP_MODE=prepare` those tools are not offered at all and `via='lan'` is
  refused, so an assistant cannot use them even if it answers with the code by itself. Reading still works.
- **The LAN access code** is read from Bambu Studio's `BambuStudio.conf` (or `BAMBU_PRINTER_ACCESS_CODE`) at the
  moment of the connection. It is never returned to the assistant, logged or written anywhere.
- **The printer's certificate** is checked before the access code is sent. The first connection keeps its fingerprint in
  `~/.config/unofficial-bambu-mcp/certificates.json`; later ones must show the same certificate, or a new one that
  Bambu Lab signed for that serial number (checked with the root certificates of Bambu Studio). Otherwise the
  connection is closed and the answer says so. After a change you know about, e.g. a new mainboard, delete that file.
  The very first connection trusts the device that answers.
- **The only cache** is `~/.config/unofficial-bambu-mcp/printers.json`: serial number → IP address, so the printer
  is found faster next time. (The Bambu Lab login, if you make one, is kept apart: see below.)

## Your Bambu Lab account

- **Used only if you log in.** `cloud_login` asks Bambu Lab to email you a login code, then logs in with it: no
  password is asked or stored. `filament_inventory` then reads the spools of your Filament Manager. Nothing in the
  account is changed.
- **The token** is written to `~/.config/unofficial-bambu-mcp/cloud.json`, readable by your user only, and is never
  returned to the assistant or logged. `cloud_logout` deletes it. `BAMBU_CLOUD_TOKEN` can be used instead of the file.

## Your files

- Projects, sliced files and print files go to `UBMCP_DIR` (default `~/Documents/unofficial-bambu-mcp`). Files that
  exist are never overwritten: a new name is picked. Opened projects are read as a copy.
- `save_filament_preset` writes a filament preset in Bambu Studio's user folder, as Bambu Studio itself does.
  Updating an existing preset copies the old file to `~/.config/unofficial-bambu-mcp/preset-backups` first.
- Slicing works in a temporary folder.
- **Post-processing scripts** (`post_process`), programs Bambu Studio can run after slicing, cannot be set by any tool.
  Those in an opened .3mf are left out of the project, with a warning that shows them. The original file still has
  them: `open_in_bambu_studio(path)` opens it as it is.

## The network

The server has no telemetry. It makes no request outside your local network, except to Bambu Lab's API
(`api.bambulab.com`, or `api.bambulab.cn`) when you use `cloud_login` or `filament_inventory`.

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's **Report a vulnerability** button (Security tab of this
repository), or write through [danielefinocchiaro.com](https://danielefinocchiaro.com). You will get an answer
within a week.
