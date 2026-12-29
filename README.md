# Le Mans Ultimate Times Bot

A timing system for Le Mans Ultimate (LMU) that records lap times with a Discord bot to display the leaderboard.

## Events and championships

The bot owner uses `/event set_token` to enter a GridOS community token in a private modal. The bot uses the operating system's credential store when available. On headless hosts without a keyring backend it writes an ignored `Discord_Bot/.simgrid-token` file with owner-only permissions on Unix. Set `SIMGRID_TOKEN_FILE` to use a different protected location. Restrict access to that location and its parent directory to the bot account.

Event managers use `/event import` to import an LMU championship or `/event create` to build a manual event. Choose separate event and announcement channels, allowed classes and the fixed-setup requirement. The round editor shows the selected round, track and current conditions. Use Edit weather to choose weather, grip and track wetness from dropdowns, and enter temperature, rain and time of day in a form. Wetness ranges from dry through damp, slightly wet, wet, very wet and extremely wet. The recorder applies these choices through LMU's `SESSSET_pract1_realroad_wet` selector. Its reported numeric values are non-linear, so the code selects by LMU's returned label instead of treating those values as millimeters. Each round starts with the previous round's settings and must be reviewed and saved. The import or create action appears on the final round, and the event is only stored after it is selected. Cancel asks for confirmation. Use `/event edit` to open event settings, classes, channels, rounds and weather, and `/event status` to enable or disable submissions and announcements. GridOS controls imported round changes.

When creating or importing an event with multiple classes, the bot asks whether to change class colors before opening the weather menu. Choose a class from the dropdown and enter a color name such as `green` or a hex code such as `#205090`. Named colors reuse the original car-class palette where possible, and text contrast is chosen automatically. Hex colors stay as entered. Leave the field blank to restore the default color, then choose **Next**. Supported names are red, green, blue, yellow, orange, purple, pink, black, white, gray, grey, silver, gold, brown, cyan, teal, lime, and navy. For imported events, `/times` matches drivers through their linked SimGrid registrations, which refresh periodically and can take up to ten minutes to update. Position medals and fastest-sector highlights keep their existing colors.

On event leaderboards, class position and delta use the driver's SimGrid championship class when available. The fastest recorded lap and each fastest sector in each class are highlighted purple. Drivers without a matched registration are grouped by their recorded car class.

Manual series can use scheduled UTC start times and a required UTC end time, or manual switching with `/event advance`. Advance moves one round forward in manually controlled series. Scheduled series advance automatically. The `/event edit` menu includes settings, channels, classes, fixed setup, round details and weather. Use `/event finish` to close a manual event and `/event publish` to publish the generated information. Announcements are replaced at round changes and removed when events finish. Events can share channels, but only one event using those channels may be enabled at a time.

Discord administrators manage event-admin roles, permanent records and the blacklist through `/admin`. The `/admin remove_times` command supports individual, track, class and full-leaderboard removal with confirmation. `/admin rename_user` changes permanent display names without altering event results.

Event managers can use `/event delete` to remove a local SimGrid import or manual event. Confirmation removes its configuration, event laps and announcement. Permanent leaderboard records and the remote SimGrid championship are preserved.

Update and restart the backend and Discord bot together when moving from the phase editor to fixed weather; the older bot expects phase-duration fields in announcements.

The recorder offers cars in the allowed classes and tries to preselect the driver's registered SimGrid car when the Discord account can be matched. It applies the round's single weather setting across the practice session. Existing saved multi-phase settings retain their data, but only their first setting is used.

Use `/times` in an event's command channel for its current round. Use `/my_times` with a track and class for your personal all-time best, or `/all_time` with a track and class to see the top ten across events. Permanent records show configured weather and measured track wetness and air temperature when available. On first startup, existing current lap rows are copied into the all-time table; previously deleted laps cannot be recovered. The backend and bot must share the database and have access to the SQL schemas and migrations in `sql/`. Back up the database before upgrading. Run `scripts/update_car_models.ps1` with LMU available to refresh model signatures and class mappings.

## Project Structure

```
LMU Times Bot/
├── Backend/        # API server for storing and retrieving timing data
├── Discord_Bot/    # Discord bot for interacting with timing data
├── Recorder/       # Application that captures lap times from LMU
├── sql/            # Database schemas and migrations
└── scripts/        # Build and setup scripts
```

## Requirements

- Python 3.10 or higher
- A Discord Developer Application ([create one here](https://discord.com/developers/applications))
- A Linux server (for hosting the Backend and Discord Bot)
- A Windows Instance (Computer, Virtual Machine, etc)

## Setup

### 1. Discord Application Setup

1. Go to the [Discord Developer Portal](https://discord.com/developers/applications)
2. Click **New Application** and give it a name
3. Navigate to **Bot** in the sidebar
4. Click **Reset Token** and copy your bot token (save it for later)
5. Navigate to **OAuth2 > URL Generator**
6. Select scopes: `bot`, `applications.commands`
7. Select bot permissions: `Send Messages`, `Embed Links`, `Attach Files`
8. Copy the generated URL and use it to invite the bot to your server

### 2. Server Setup

Clone the repository and run the setup script:

```bash
git clone https://github.com/AdamTuraj/LMU-Times-Bot.git
cd "LMU-Times-Bot"
chmod +x scripts/setup.sh
./scripts/setup.sh
```

The setup script will:

- Create virtual environments for the Backend and Discord Bot
- Install required dependencies
- Prompt you for configuration values (Discord token, API keys, etc.)

### 3. Recorder Executable Generation

On Windows, install the Rust toolchain and its Windows build prerequisites. From the project root, build the recorder with the backend URL embedded:

```powershell
.\scripts\build_recorder.ps1 -BackendUrl http://localhost:8000
```

For a deployed server, replace the URL with its backend address. The script asks for a recorder name, which sets the window title, tray tooltip, and default executable filename. Press Enter to use `LMU Times Recorder`. The release build is optimized for file size and strips symbols. The script embeds the app icon and writes the executable to `Recorder\dist\<RecorderName>.exe`, replacing a previous build at that path. The LMU API defaults to `http://localhost:6397` and can be changed at build time with `-LmuUrl`. Use `-OutputPath` to choose a different executable location.

When a fixed setup is required, a session-best lap observed during a custom or unreadable setup is not submitted after the default setup is restored. The recorder waits for a valid recovery reading and then for a faster lap. LMU supplies setup and lap data as separate snapshots, so a setup change between polls cannot be verified conclusively.

### 4. Systemd Services

Create systemd service files to run the Backend and Discord Bot in the background.

**Backend Service:**

```bash
sudo nano /etc/systemd/system/lmu-backend.service
```

```ini
[Unit]
Description=LMU Times Bot Backend API
After=network.target

[Service]
Type=simple
User=<username>
WorkingDirectory=/home/<username>/LMU-Times-Bot/Backend

EnvironmentFile=/home/<username>/LMU-Times-Bot/Backend/.env

ExecStart=/home/<username>/LMU-Times-Bot/Backend/.venv/bin/uvicorn main:app --host ${HOST} --port ${PORT}

Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

**Discord Bot Service:**

```bash
sudo nano /etc/systemd/system/lmu-discord-bot.service
```

```ini
[Unit]
Description=LMU Times Discord Bot
After=network.target lmu-backend.service

[Service]
Type=simple
User=<username>
WorkingDirectory=/home/<username>/LMU-Times-Bot/Discord_Bot
ExecStart=/home/<username>/LMU-Times-Bot/Discord_Bot/.venv/bin/python bot.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

**Enable and start the services:**

```bash
sudo systemctl daemon-reload
sudo systemctl enable lmu-backend lmu-discord-bot
sudo systemctl start lmu-backend lmu-discord-bot
```

**Check service status:**

```bash
sudo systemctl status lmu-backend
sudo systemctl status lmu-discord-bot
```

**Check logs:**

```bash
sudo journalctl -u lmu-backend.service
sudo journalctl -u lmu-discord-bot.service
```

The backend also writes a rotating log file at `Backend/logs/backend.log` by default.
Set `BACKEND_LOG_FILE` or `LOG_FILE` in `Backend/.env` to use a different path.

### 5. Nginx Reverse Proxy (optional)

Use [scripts/nginx.conf.example](scripts/nginx.conf.example) to serve the backend on a public domain. The following commands assume Debian/Ubuntu with nginx, Certbot, and its nginx plugin installed. Point your domain's DNS records to this server first.

Set `HOST=127.0.0.1` and `PORT=8000` in `Backend/.env`, then restart the backend:

```bash
sudo systemctl restart lmu-backend
sudo cp scripts/nginx.conf.example /etc/nginx/sites-available/lmu-times-bot
sudo nano /etc/nginx/sites-available/lmu-times-bot
```

Replace `api.example.com` with your domain. If you changed the backend port, update `proxy_pass` to match. Enable the site and validate the configuration before reloading:

```bash
sudo ln -s /etc/nginx/sites-available/lmu-times-bot /etc/nginx/sites-enabled/lmu-times-bot
sudo nginx -t && sudo systemctl reload nginx
```

Allow inbound TCP ports **80 and 443** in your firewall and hosting provider's network rules. Keep port 8000 private when using nginx. Enable HTTPS and HTTP-to-HTTPS redirection:

```bash
sudo certbot --nginx -d api.example.com --redirect
sudo certbot renew --dry-run
```

Use your actual domain in the Certbot command. Set `DISCORD_CALLBACK_URL=https://api.example.com/discord/callback` in `Backend/.env` and register that exact URL in your Discord application's OAuth2 redirects. Restart `lmu-backend` after changing its configuration. Use `https://api.example.com` as the Recorder's backend API URL; keep `APPLICATION_CALLBACK` as the Recorder's local callback address.

Verify the public endpoint:

```bash
curl --fail https://api.example.com/version
```

See the [nginx proxy documentation](https://nginx.org/en/docs/http/ngx_http_proxy_module.html) and [Certbot nginx instructions](https://eff-certbot.readthedocs.io/en/stable/using.html#nginx) for details.

### 6. Firewall Configuration (direct backend access)

If you are exposing the Backend API directly without nginx, open its port:

```bash
# Using UFW (Ubuntu/Debian)
sudo ufw allow 8000/tcp
sudo ufw reload

# Using firewalld (RHEL/CentOS)
sudo firewall-cmd --permanent --add-port=8000/tcp
sudo firewall-cmd --reload
```

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.
