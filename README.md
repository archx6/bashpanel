# Bashpanel

I got tired of opening five terminals just to figure out which one was running my server. So I made a small panel for the scripts I already had.

Point it at a folder, pick the scripts you care about, and start or stop them from one page. Bashpanel leaves your files where they are.

![Bashpanel showing a running docs server, a switch and two tasks](docs/dashboard.png)

## Get started

You'll need Python 3.12 or newer. Download the ZIP from **Code → Download ZIP**, extract it somewhere you want to keep it, and run Bashpanel as your normal user.

### Windows

Double-click **install.cmd**. It creates a virtual environment in the project folder, installs the dependencies, adds **Bashpanel Desktop** to the Start menu and opens the window.

Next time, use the Start menu or **start.cmd**. Closing the window keeps the server running. Double-click the lavender `>_` in the notification area to reopen it, or right-click it to quit the server. If the desktop window won't open, check that the [WebView2 Runtime](https://developer.microsoft.com/en-us/microsoft-edge/webview2/) is installed.

For a browser-only setup, run `install.cmd --no-launch` and then `.venv\Scripts\python.exe -m panel`.

### Linux and WSL

Open a terminal in the extracted folder. On Debian or Ubuntu, install `python3-venv` if your Python installation doesn't include it.

```sh
sh install.sh
sh start.sh
```

Open [127.0.0.1:8901](http://127.0.0.1:8901/) in a browser. Keep the terminal open while you use the panel. Press Ctrl+C to stop the server. You can use the Windows browser with a server running in WSL.

For an optional tray icon on a Linux desktop, use a desktop that supports AppIndicator. On Debian or Ubuntu, install `python3-gi`, `gir1.2-gtk-3.0` and `gir1.2-ayatanaappindicator3-0.1`, then run `sh install.sh --tray` and `sh start.sh tray`. This lets the virtual environment use the system GTK bindings. The server still works without a tray.

## Add your first script

1. Click **Add** and browse to a script. To look through a whole folder, add it under **Settings → Additional scan folders** and click **Scan**.
2. Choose the type below. If the script takes arguments, put one per line.
3. Save it, click **Start** or **Run**, and open **Log** to see what happened.

| Type | When to use it | Example |
| --- | --- | --- |
| Service | Something that stays running | A local API listening on port 8000 |
| Task | Something that finishes | A backup script |
| Switch | Separate commands turn something on and off | A script that takes `on` or `off` |

For a service, enter the port you actually want to monitor. Bashpanel checks for a listening TCP socket. An open port doesn't tell you whether the app behind it is healthy. Without a port, Bashpanel tracks processes. Switches remember the last command and can't see changes made elsewhere.

Windows supports Python, PowerShell, batch and Bash scripts. Linux supports Python, Bash and PowerShell. Install the interpreters you use and adjust their paths in **Settings → Interpreters**. You can override the interpreter and working directory per entry.

### Small things that help

- **Scan** checks linked script folders and any extra folders when you open the panel or click the button. It skips subfolders. The browser remembers which unlinked files you've seen and flags new or modified ones. Scanning never runs a script.
- **Exclusive groups** are handy if two servers need the same port or GPU. Give them the same group name and Bashpanel will ask before switching. For shared ports, set distinct process patterns so external instances can be identified.
- **Requires** lets a task check that a service is running before it starts.
- **Stop script** lets a service shut itself down. Otherwise Bashpanel terminates its tracked process tree. Check the process match before stopping anything started outside Bashpanel.
- **Logs** include stdout and stderr. You can limit their size, keep a fixed number of runs, or redact matching text.

Bashpanel manages scripts and their processes. It doesn't enumerate the Windows Services console or systemd units.

## Access and passwords

The default is **This PC only**, port **8901**, with no password. Anyone who can reach the panel can use it. On a shared computer, set a password first.

To use another device on a trusted network, open **Settings**, set a password, sign back in and change **Access** to **Local network**. Save and open `http://<computer-ip>:8901/` on the other device. You can also bind to a specific local IP and change the port. Your firewall may need a rule for the chosen port.

**Keep Bashpanel off the public internet.** It uses plain HTTP, including for sign-in. A password restricts access but doesn't encrypt traffic. Remote editing is off by default and requires a password. Only give it to people you trust to run code as your user.

<details>
<summary>Show settings</summary>

![Settings with local access selected and network options collapsed](docs/settings.png)

</details>

To remove a password, disable remote editing and save. Then select **Change or remove password**, enter the current password and leave the new one empty. Changing a password signs everyone out.

## Files and troubleshooting

Settings, password hashes, sessions and logs live in `data/`. Keep that folder private. Back it up before updating. You can set `BASHPANEL_DATA` to an absolute path for a separate instance. Use a different port for each instance.

If the panel won't start, check `data/panel.log` for a port conflict or a bind address that's no longer available. With Bashpanel stopped, you can edit `settings.bind` and `settings.port` in `data/config.json` to restore local access.

Quitting the server leaves managed processes running. Stop them in the panel first if you want them gone too.

## Contributing

Bug reports are welcome. Include the OS, Python version, steps to reproduce and what you expected. A tiny example script beats a dump of your configuration. Remove paths, tokens and other private information from logs.

Run `python tests/check.py` inside the virtual environment. The tests use temporary folders, loopback ports and sample processes. For frontend changes, run `node --check panel/static/app.js` too. Node isn't needed to run Bashpanel.

## License

[MIT](LICENSE)
