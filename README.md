# BOLT Commander

<p align="center">
  <img src="packaging/bolt-commander.png" alt="BOLT Commander thunderbolt icon" width="160" height="160">
</p>

Unofficial fan app for **Sphero BOLT** and **Sphero BOLT+**. Drive, aim, draw on the matrix / LCD, watch sensors, rebind keys, use a controller or a Force Band, and (optionally) talk to the bot with Hey BOLT AI mode.

Made by **Cookie Gamer**. Not made by or connected to Sphero. Spun off from [Bot Commander](https://github.com/Codelabtechfan/bot-commander) so the BOLT and BOLT+ can have their own app, with the same look and the same connection fixes.

Every GitHub release includes a Windows exe, Linux packages (a Debian `.deb`, an Arch `PKGBUILD` plus a prebuilt `.pkg.tar.zst`, an AppImage, and a portable `.tar.gz`), **and** an Android APK (phones and Chromebooks).

## Features
- Connects only to Sphero BOLT (`SB-xxxx`) and BOLT+ (`BP-xxxx`), with equal support and no bias
- BOLT 8x8 RGB LED matrix drawer and a separate BOLT+ 128x128 LCD drawer
- Aim, drive, surface presets (including the carpet fix) on the Drive screen, expressions and LEDs
- Optional **AI mode** (off by default) on the Drive tab where Patrol used to be: say **Hey BOLT** (or hold **V** / Push to talk), the bot stops, listens, and scrolls a short answer on the BOLT 8x8 or BOLT+ screen
- Paste an API key in **AI settings** (Google Gemini is the recommended free option; OpenAI-compatible providers such as Groq are supported). The key stays on this device only
- Optional **Free roam** in AI mode: the bot wanders gently and turns away from bumps, then stops immediately for Hey BOLT and resumes afterwards
- All sensors on for both models
- Rebindable keyboard controls, plus game controllers
- Force Band control of the BOLT (push, pull, turn)
- Demo BOLT and Demo BOLT+ buttons so you can try the screens without hardware
- Debug log with Motor test, Probe band, Save log, Copy and Share
- Display / fullscreen options, including Chromebook-friendly Android
- In-app update checker pointed at this repo

## How to use (Windows 11)
1. Turn on Bluetooth: Settings > Bluetooth & devices > Bluetooth **On**. Don't pair the robot in Windows; the app connects by itself.
2. Take your BOLT or BOLT+ off the charger and wake it up (pick up / shake). Keep it close to the PC.
3. Close the official Sphero app on any phone, otherwise the robot stays connected to the phone.
4. Double-click `BoltCommander.exe`. If Windows SmartScreen pops up, click **More info > Run anyway**.
5. Press **SCAN**, then tap your BOLT or BOLT+ to connect. Only one can be connected at a time. **+ Demo BOLT** and **+ Demo BOLT+** let you try the screens with no hardware.

## How to use (Linux)
Builds are x86_64. Pick one:

- **Debian / Ubuntu and similar:** `sudo apt install ./bolt-commander_<version>_amd64.deb` (or `sudo dpkg -i` that file, then `sudo apt-get install -f` if it asks for BlueZ). Start **BOLT Commander** from the menu, or run `bolt-commander`.
- **Arch / Manjaro and similar:** `sudo pacman -U bolt-commander-<version>-1-x86_64.pkg.tar.zst`. Or put `PKGBUILD` and `bolt-commander.install` in a folder and run `makepkg -si` (it downloads the portable tarball from the same release).
- **AppImage:** `chmod +x BoltCommander-<version>-x86_64.AppImage` and run it. No install needed.
- **Portable tarball:** unpack `BoltCommander-linux-x86_64.tar.gz` and run `./BoltCommander`. `./install.sh` copies it to `~/.local/bin/bolt-commander` and adds a menu entry.

### Bluetooth and udev on Linux
The robots talk Bluetooth Low Energy through BlueZ. You do **not** pair them in the GNOME/KDE Bluetooth settings; the app connects by itself. Close the official Sphero app on any phone first.

1. Install BlueZ and start the service:

       Debian/Ubuntu:  sudo apt install bluez
                       sudo systemctl enable --now bluetooth
       Arch:           sudo pacman -S bluez bluez-utils
                       sudo systemctl enable --now bluetooth

2. Add your user to the `bluetooth` group, then **log out and back in**:

       sudo usermod -aG bluetooth "$USER"

3. The `.deb` and Arch packages already install udev rules for USB Bluetooth adapters. For the AppImage or tarball, install them once:

       sudo cp udev/99-bolt-commander.rules /etc/udev/rules.d/
       sudo udevadm control --reload-rules
       sudo udevadm trigger

   (The rule file is inside the tarball; the same file is in the repo at `packaging/linux/99-bolt-commander.rules`.)

4. Wake the robot, keep it close, and press **SCAN**.

Saves go in `$XDG_CONFIG_HOME/bolt-commander` or `~/.config/bolt-commander`. That folder is separate from Bot Commander.

## How to use (Android / Chromebook)
1. Install `BoltCommander-<version>.apk` (sideload). On a Chromebook, use the Android container, not Linux / Crostini — Crostini usually cannot see Bluetooth.
2. Allow Bluetooth (and Location on Android 11 and older — the app does not read your GPS; Android treats a BLE scan as a location scan). If you want Hey BOLT / push-to-talk, also allow the Microphone permission.
3. Wake the BOLT or BOLT+, close the official Sphero app, and press **SCAN**.
4. Keyboard, controllers and the Force Band work the same as on desktop.

Do not pair the robot in the system Bluetooth settings. Play Protect may scan the APK the first time you install it because it does not come from the Play Store; that is Android, not the app.

Saves stay in the app's private storage. They are kept when you install a newer APK over this one.

## Controls
- **W/S** or arrow keys: forward / back. Reverse rolls straight back without spinning the BOLT around.
- **A/D** or left/right: turn
- **Shift**: boost    **R**: reverse    **Q/E**: speed -/+
- **1–9**: expressions    **H**: aim    **Space**: stop    **Esc**: disconnect
- **V**: push to talk (AI)    **F7**: cycle surface (hard / carpet / rug / outdoor)
- **F11**: display mode
- Open **Keybinds** to change any of these, including controller buttons
- AI mode lives on the Drive tab (the middle button, where Patrol used to be). You can also open **AI settings** without a bot connected, to paste a key first
- Force Band: push to drive forward, pull to reverse, left/right to turn

## Android notes
Almost everything in the desktop app is in the Android build.

- The in-app updater cannot swap the running APK itself. **Update now** opens the new APK download (or the releases page) so you can install it.
- **Open folder** cannot open a system file manager into private app storage. Use **Save log**, **Copy** or **Share** on the Debug log page instead.
- **Display** uses immersive fullscreen (hiding the system bars) rather than a desktop-style exclusive/borderless mode, which ChromeOS often rejects in a freeform window. Back returns to a window.
- A custom 128x128 picture still cannot be sent to a BOLT+ over Bluetooth (the official 8x8 emulator limit).
- This app has not been tested on every phone. Please test with a real BOLT and send a Save log if something fails.

## License and credits
Unofficial fan app by Cookie Gamer. Not affiliated with Sphero. Uses no official Sphero artwork. The thunderbolt icon is original to this project.

The Bluetooth connection code carries over the Bot Commander fixes for Android BLE (ClassLoader / HandlerThread, notifications, write-without-response, keep-alive, and true reverse).

v1.1.1 keeps the robot awake and recovers if the link goes quiet: keep-alive pings, sleep re-wake, 14 Hz drive coalescing, 2-second command waits, and auto-reconnect were already in 1.1.0. This release stops polling a blocking light-sensor command that could freeze the worker, treats only real write acknowledgements as proof the robot is responding, logs a heartbeat every 30 seconds (so **Save log** shows last ack / notify / write times), and automatically reconnects if the app is still “connected” but has had no write ack and no sensor notifications for more than 10 seconds. The status line then says **No response from … — reconnecting…**. On Android / Chromebook the app holds a partial wake lock while a real BOLT is connected so the system is less likely to freeze Bluetooth after a few idle minutes.

v1.1.2 fixes a crash when opening the AI tab (including with the demo bots). Pygame cannot draw a string that contains a NUL character; a Windows clipboard paste (often UTF-16) or a microphone device name could put one in the API key, base URL, model, or status line and close the whole app. Every font draw now strips NULs and control characters, each screen is drawn inside a guard so a draw error shows a banner instead of quitting, and a damaged ai_settings.json falls back to defaults. The Windows and Linux builds now bundle Vosk's native libraries so offline Hey BOLT can load; if Vosk is still missing, the app says to use Push to talk with a cloud API key instead of showing a raw missing-file error.

