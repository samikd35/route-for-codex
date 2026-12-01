# Route for Codex

[![MIT license](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Route adds your OpenAI project models to Codex CLI and Desktop. With a file-backed ChatGPT sign-in, you can switch between ChatGPT and your project key in the same conversation. With a project key alone, you can use Route for coding and image generation. The gateway runs on your computer.

## Install the beta candidate

On macOS or Windows, open a terminal in your project folder. With Node.js, npm and Git installed, run the pinned installer.

```sh
npx github:samikd35/route-for-codex#7e1d3c1d4ad2f724e5593e2131fc9ad3b07804fc
```

Add `--install-only` to connect later or `--verbose` to see installation details. The installer adds the official Codex CLI if it is missing. For an update, use the command published for the new candidate.

The [installer](https://github.com/samikd35/route-for-codex/commit/7e1d3c1d4ad2f724e5593e2131fc9ad3b07804fc) verifies the SHA-256 of the [tested Route source](https://github.com/samikd35/route-for-codex/commit/f34c7386fcf3005f7f2ace1b4d38dc78f27c4258) before unpacking it. [Beta test results](docs/qualification.md#december-1-beta-candidate)

<details>
<summary>Install without Node.js or Git</summary>

**macOS Terminal**

```sh
(
  set -e
  file="$(mktemp)"
  trap 'rm -f "$file"' EXIT
  curl -fsSL 'https://raw.githubusercontent.com/samikd35/route-for-codex/7e1d3c1d4ad2f724e5593e2131fc9ad3b07804fc/install.sh' -o "$file"
  printf '%s  %s\n' '82bcc29a7f41db50df8f6ed6491fa9bfcfd6ba292d1f0544939db888b849771c' "$file" | shasum -a 256 -c -
  /bin/bash "$file"
)
```

**Windows PowerShell**

```powershell
$file = Join-Path ([IO.Path]::GetTempPath()) ("route-" + [guid]::NewGuid() + ".ps1")
try {
    Invoke-WebRequest -UseBasicParsing 'https://raw.githubusercontent.com/samikd35/route-for-codex/7e1d3c1d4ad2f724e5593e2131fc9ad3b07804fc/install.ps1' -OutFile $file -ErrorAction Stop
    if ((Get-FileHash $file -Algorithm SHA256).Hash -ne 'f9be7e43185390e470b7b9e318ed58a855c6087b6ac8efb6c259ddb7e5192608') {
        throw 'Installer checksum mismatch'
    }
    & $file
} finally {
    Remove-Item -LiteralPath $file -ErrorAction SilentlyContinue
}
```

To install only, pass `--install-only` to the downloaded macOS script or `-InstallOnly` to the Windows script.

</details>

## Connect and choose who pays

1. Enter your project API key at the private setup prompt. Verifying a new key makes **two billable model requests** to your project.
2. When setup reports **Ready to use Route**, open the model picker in Codex Desktop or type `/model` in the CLI. Reopen an existing native chat once to load the combined picker.
3. Choose a model for your next turn. Route shows the project models your key can access.

| Model in the picker | Billing account |
| --- | --- |
| Ordinary Codex model, such as **GPT-6.2 Sol** | Your signed-in ChatGPT account |
| Branded model, such as **Route 6.2 Sol** | Your OpenAI API project |

If your project runs out of credit, select an ordinary model to continue with ChatGPT. To turn off Route, run `route-for-codex disconnect`. An open native chat can continue on the same thread. For an API-key-only session, replenish the project or replace its key to continue using Route models.

## Manage the connection

| Command | Use it to |
| --- | --- |
| `route-for-codex onboard` | Set up or verify a project key |
| `route-for-codex status` | Check the local project relay and model gateway |
| `route-for-codex reconnect` | Reconnect a saved key or repair an unavailable gateway |
| `route-for-codex replace` | Switch project keys |
| `route-for-codex disconnect` | Restore your previous Codex settings and keep a saved key |
| `route-for-codex forget` | Disconnect and remove the saved key from this device |

A healthy local connection can still receive a project quota error from OpenAI. If status reports an unavailable gateway, run `route-for-codex reconnect`, then reopen the chat. Before uninstalling, run `disconnect` or `forget` so Route restores the settings it changed.

Route uses the operating system’s credential store and offers session-only use if secure storage is unavailable. A separate OS account isolates the credential store for testing. `CODEX_HOME` and `ROUTE_HOME` select the Codex profile and Route’s local state.

## Platform coverage

| Platform | Available for testing |
| --- | --- |
| macOS | Terminal installer and development Apple Silicon package. The CLI and bundled Desktop engine have exercised same-chat disconnect. Interactive Desktop qualification is open. |
| Windows | Terminal installer and per-user x64 development package. Interactive setup, restart and Codex Desktop still need Windows 11 testing. |
| Debian 13 | Development `.deb`. Graphical Desktop, login recovery and Secret Service still need testing on a desktop system. |

Development packages are available from the [native installer workflow](https://github.com/samikd35/route-for-codex/actions/workflows/build-installers.yml). For a beta report, include the OS, CPU architecture, Route commit, Codex version, client and the steps you took. Remove keys and authorization headers from anything you share. [Platform qualification record](docs/qualification.md)

## Development

From a clone, check out the tested revision to reproduce this candidate. Source builds use Python 3.11+ with Tk (3.13+ on Windows), a Codex CLI with `codex debug models --bundled`, and Homebrew on Apple Silicon macOS or Go on other build hosts.

```sh
git clone https://github.com/samikd35/route-for-codex.git
cd route-for-codex
git checkout --detach f34c7386fcf3005f7f2ace1b4d38dc78f27c4258
python3 tools/install.py --connect
.venv/bin/python -m unittest discover -v
```

On Windows, use `py -3.13 tools\install.py --connect`. Omit `--connect` to install only. On macOS, `--from-go` builds the relay when the Homebrew bottle is unavailable. Keep the checkout in place so Codex can launch its helpers. The automated suite uses disposable profiles and fixture credentials.

<details>
<summary>Build a native development package</summary>

Build on the target OS. The macOS package contains Route.app and a login agent, the Windows per-user installer adds Start menu and login shortcuts, and the Debian package adds an application entry and a terminal command.

```sh
.venv/bin/python -m pip install 'pyinstaller>=6.12,<7'
.venv/bin/python tools/package.py
```

To build the Debian package in a container, run the following command.

```sh
docker buildx build --output type=local,dest=dist -f tools/linux.Dockerfile .
```

</details>

Read the [architecture](ARCHITECTURE.md), [combined model picker proof](docs/combined-picker-proof.md), [API-key-only image example](docs/api-key-only-images.md), and [release checks](docs/qualification.md) for implementation details and reproducible tests.

## License

Route is licensed under the [MIT License](LICENSE), copyright 2026 Route contributors. The bundled Caddy relay carries the [Apache License 2.0](route/bin/LICENSE).
