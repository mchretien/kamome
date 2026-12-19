# kamome

**Your manga, ready to read on a Kindle or a Kobo.** Search a title, tick chapters or whole volumes: kamome downloads them, assembles them, converts them for your exact e-reader and delivers them, by e-mail (Kindle), through Dropbox (Kobo) or as a download to copy over USB.

[Français](README.fr.md)

kamome is a small self-hosted web app: it runs at home in Docker, and you use it from your browser, on a computer or a phone. Under the hood:

- [Suwayomi-Server](https://github.com/Suwayomi/Suwayomi-Server) finds and downloads the chapters;
- [MangaDex](https://mangadex.org) is only used to know which chapters make up which volume;
- [Kindle Comic Converter (KCC)](https://github.com/ciromattia/kcc) converts the pages for your e-reader model;
- [calibre](https://calibre-ebook.com) builds the Kindle file (AZW3) for USB copies, with real page numbers.

> **kamome does not provide, name or recommend any source or extension repository.** You enter your own extension repository during setup. What you download, and from where, is your responsibility: respect copyright and the terms of the sources you use.

## Contents

- [What kamome does](#what-kamome-does)
- [Before you start](#before-you-start)
- [Installation](#installation)
- [Step-by-step setup](#step-by-step-setup)
- [Everyday use](#everyday-use)
- [Getting books onto the e-reader](#getting-books-onto-the-e-reader)
- [Running kamome on a server](#running-kamome-on-a-server)
- [Maintenance](#maintenance)
- [Troubleshooting](#troubleshooting)
- [Development](#development)

## What kamome does

- **Free-text search**, in English or French: `title volume 3`, `title v1-3`, `title ch 120-124`, `title latest chapter`. All your sources are searched at once, and the ones with the most results come first.
- **Complete volumes**: kamome groups chapters into volumes using MangaDex, flags incomplete volumes and lists the missing chapters.
- **The right screen size**: one KCC profile per Kindle model (12 models) and Kobo model (15 models).
- **Automatic delivery**: by e-mail to the Kindle, through Dropbox to the Kobo. A book is never sent twice by mistake, and failures are retried.
- **Subscriptions**: follow a series and every new chapter arrives on its own.
- **Job tracking**: a persistent queue (it resumes after a restart), a readable log, cancel and retry.
- **History**: your latest searches and recently opened mangas, one click away.
- **Security**: passkey sign-in, no password; passwords and tokens encrypted at rest, never shown again or logged; no port open to the outside by default.
- English and French interface, light or dark theme, installable on a phone's home screen.

## Before you start

You need:

- **Docker**: Docker Desktop on Windows or macOS, or Docker Engine with Compose v2 on Linux.
- **About 3.5 GB of free memory** for the whole stack (the app, Suwayomi and FlareSolverr), and a few GB of disk for the Docker images and your books.
- **The URL of an extension repository** for Suwayomi (the link to its index file, often `index.min.json`). kamome ships none.
- **Depending on your e-reader:**
  - *Kindle*: your Amazon account, and a mailbox that will send the books (a Gmail account is enough);
  - *Kobo*: a USB cable and, for wireless delivery, a Dropbox account (the free one is enough) and a Kobo model that offers Dropbox.

## Installation

1. **Get the project**
   ```bash
   git clone https://github.com/mchretien/kamome.git
   cd kamome
   ```
2. **Start it**
   ```bash
   docker compose up -d
   ```
   The first time, Docker builds the image and Suwayomi initialises: allow a few minutes. No `.env` file is needed.
3. **Get the setup code.** On its first start, kamome prints a single-use code in its logs, valid for a limited time:
   ```bash
   docker compose logs app | grep -B1 -A1 "Setup code"
   ```
   Code expired? `docker compose restart app` issues a new one.
4. **Open http://localhost:8080/setup**, enter the code and create your **passkey**: your browser offers to use the device's fingerprint, face, PIN or your password manager. That is how you sign in from then on, with no password.

   kamome has a single user: you. You can add more passkeys (phone, another computer) in *Settings › Security*.

The setup wizard then starts on its own.

## Step-by-step setup

The wizard has four steps. Everything can be changed later in *Settings*, where every step is also an edit page.

### 1. E-reader

Choose **Kindle** or **Kobo**, then your exact model: kamome prepares pages at that screen's resolution. One e-reader at a time, but you can switch whenever you like; books already prepared stay downloadable in both formats.

**With a Kindle**, delivery goes through e-mail (*Send to Kindle*). Two settings are made on Amazon, once and for all:

1. On the Amazon site your Kindle is registered on, open *Manage Your Content and Devices › Preferences › Personal Document Settings*.
2. Under *Send-to-Kindle E-Mail Settings*, copy your e-reader's address (it ends with `@kindle.com`) and paste it into kamome.
3. Further down, under *Approved Personal Document E-mail List*, add the address that will send the books (the one from the next step, for example your Gmail address). **Without this, Amazon silently drops the e-mails.**
4. Pick your Kindle model in kamome, then *Save and continue*.

**With a Kobo**, just pick the model (shown in the Kobo's *Settings › Device information*). Books are prepared in Kobo format (`.kepub.epub`), which the Kobo opens with its smoothest reader.

> **Kobo: experimental.** Kobo support (`.kepub.epub` format, Dropbox delivery) is covered by automated tests but not yet tried on a real e-reader. Feedback is welcome in the issues.

### 2. E-mail (Kindle)

kamome sends books from your own mailbox. The easiest is a Gmail account with an *app password*:

1. Turn on **2-Step Verification** on the Google account (*Google Account › Security*). It is required for the next step.
2. Create an **app password** at [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords). Google shows a 16-letter code.
3. In kamome, click the **Gmail** button: server `smtp.gmail.com`, port `587` and STARTTLS security are filled in. Use your full Gmail address as the username and as the sender address, and paste the 16-letter code as the password (with or without spaces).
4. Check that this Gmail address is in Amazon's approved e-mail list (step 1).
5. Click **Test sending to Kindle**: a small test book should reach the e-reader within a few minutes.

Another mail provider? Just enter its SMTP server, port and security (usually STARTTLS on port 587, or SSL on port 465).

Two optional settings on this page:

- **Your personal address**: it receives the fallback sign-in link, failure alerts and, if you turn it on, a notice for every delivery. Left empty, these go to the sender address.
- **Maximum e-mail size** (24 MB by default): a heavier file is not e-mailed, it stays in the Library. See [Size limits](#size-limits-kindle).

With a Kobo, this step is replaced by the next one. It stays available in *Settings › E-mail* for alerts and the fallback sign-in link.

### 2. Dropbox (Kobo, optional)

A Kobo has no e-mail address. It can, however, download what you put in your Dropbox: once Dropbox is linked, every prepared book goes to your Dropbox and the Kobo picks it up at its next Wi-Fi sync. Without Dropbox, you copy books over USB from the Library: click *Skip*.

> Dropbox is only offered on some recent, up-to-date Kobo models (from the information available: Forma, Sage, Elipsa, Elipsa 2E, Libra Colour; Kobo publishes no official list). If your Kobo's menu has no *Dropbox*, use the USB cable.

Setup is done once, in about 5 minutes:

1. **Link the Kobo to Dropbox.** On the Kobo, on Wi-Fi, open *More › Dropbox* and tap *Link*: a code appears. On your computer or phone, enter it at [kobo.com/dropbox](https://www.kobo.com/dropbox) and sign in to Dropbox. An *Apps › Rakuten Kobo* folder appears in your Dropbox.
2. **Create a Dropbox app** (free), signed in to the same account: at [dropbox.com/developers/apps/create](https://www.dropbox.com/developers/apps/create), choose *Scoped access*, then *Full Dropbox* (needed to write into the Kobo's folder), give it a unique name such as `kamome-yourname`, and click *Create app*. The app is only for you: nothing to publish or get approved.
3. **Let it write files**: *Permissions* tab, tick `files.content.write` and `files.content.read`, then click *Submit* at the bottom of the page.
4. **Copy the app key**: *Settings* tab, copy the *App key* value, paste it into kamome, then *Save the key*. The *App secret* is not needed.
5. **Authorise kamome**: click *Open Dropbox to authorise*, accept, copy the code Dropbox shows, paste it into kamome, then *Link Dropbox*.

kamome then checks that the Kobo's folder exists and warns you if it doesn't (step 1 hasn't been done). Dropbox access is encrypted in the database and can be removed at any time with *Disconnect*.

A free Dropbox account has 2 GB, about ten volumes. When space runs out, kamome removes from Dropbox the oldest books it put there itself, and only those: your other files are never touched.

### 3. Sources

kamome relies on Suwayomi, which runs *extensions*: one per source site.

1. Paste the **URL of your extension repository** (the link to its index file) and save. The list of available extensions appears.
2. **Install the extensions** you want. Filter by language or name to find your way.
3. Some sources sit behind an anti-bot page: tick **Use FlareSolverr** (bundled with kamome) so Suwayomi can get through it.

### 4. Summary

A recap points out anything missing. Click *Finish*: you land on the home page, ready to search.

### Settings worth knowing

In *Settings › Preferences*:

- **Preferred chapter language**: search queries sources in that language first; the others stay one click away.
- **How long a book waits** for a download before it is removed (6 hours by default, see below).
- **Delivery notices** by e-mail for every book sent to the e-reader.
- **Appearance**: system, light or dark theme (also from the moon/sun button at the top of the page).

In *Subscriptions*: how often new chapters are checked (every 60 minutes by default).

## Everyday use

1. **Search** a title in the search bar, with or without a volume or chapter. Understood words: `volume`, `vol`, `v`, `tome`, `t`, `chapter`, `ch`, `c`, `latest chapter`; lists with commas (`volumes 1,4,7`), ranges with a dash (`v1-3`).
2. **Open the manga** and check the suggested MangaDex match: it is what groups chapters into volumes. Confirm it once and kamome remembers it.
3. **Tick volumes** (or *All volumes*), or send a single chapter, then *Prepare ticked volumes*. If a volume is incomplete, kamome asks whether to prepare it anyway or wait.
4. **Follow progress** in *Activity*: download, assembly, conversion, delivery. A job can be cancelled at any time, retried if it failed, and removed from the history once finished.
5. **Find your books** in the *Library*: download, send or resend to the e-reader, remove the file. kamome keeps no files: a book is removed from the server once delivered, half an hour after you download it, or after a few hours at most. The Library keeps the history, and *Download* or *Send* on a book whose file is gone builds it again from its source (follow it in *Activity*, and download it from there).
6. **Subscribe** from a manga's page to receive every new chapter automatically.

## Getting books onto the e-reader

| | Automatic | From the Library |
|---|---|---|
| **Kindle, by e-mail** | Chapters under the maximum size go out on their own. | *Send to Kindle* for a volume, if it fits under the limit. |
| **Kindle, over USB** | | *Kindle (AZW3)* button: plug the Kindle in and copy the file into its `documents` folder. |
| **Kobo, through Dropbox** | Every prepared book goes to Dropbox. | *Send to Kobo* to send a book again. |
| **Kobo, over USB** | | *Kobo* button: plug the Kobo in, copy the file to its root, then eject it. |

The Kindle file (AZW3) is built the first time you download it (a few seconds), then kept. It shows real page numbers and reads right to left, like a file made by KCC.

### Size limits (Kindle)

- **Amazon** accepts up to **50 MB per e-mail** (and at most 25 attachments).
- **Your mail provider** is usually stricter. Gmail caps messages at 25 MB, and an attachment grows by about a third once encoded into the e-mail. Hence kamome's default: **24 MB**.
- You can set this limit between 1 and 50 MB in *Settings › E-mail*. kamome also checks the size advertised by the mail server.
- A full volume is often over the limit: it waits in the Library for a few hours, to download and copy over USB; after that, *Download* builds it again.

## Running kamome on a server

By default the interface only listens on `127.0.0.1:8080`: it is only reachable from the machine running it. That is on purpose. On a server, pick one of the options below to reach it from your other devices.

> **Passkeys only work over HTTPS, or on `localhost`.** An address such as `http://192.168.1.20:8080` cannot be used to sign in. That is a browser rule, not a kamome one.

### With your own domain (automatic HTTPS)

1. Point a DNS record (A or AAAA) of your domain to the server, and open ports **80** and **443**.
2. Copy `.env.example` to `.env` and fill in:
   ```dotenv
   DOMAIN=manga.example.org
   ACME_EMAIL=you@example.org
   ```
   `ACME_EMAIL` is optional: Let's Encrypt only uses it to warn you if a certificate is about to expire.
3. Start with the `public` profile:
   ```bash
   docker compose --profile public up -d
   ```
   The bundled Caddy gets and renews Let's Encrypt certificates on its own.

### Behind an existing reverse proxy

Keep the default start, point your proxy at `127.0.0.1:8080`, and set the public address in `.env`:

```dotenv
PUBLIC_URL=https://manga.example.org
```

For nginx, see [docs/nginx.example.conf](docs/nginx.example.conf): turn buffering off so large downloads stream, and forward the `Host` and `X-Forwarded-*` headers.

### Without a domain, through an SSH tunnel

From your computer, open a tunnel to the server, then use http://localhost:8080 as if kamome ran locally:

```bash
ssh -L 8080:127.0.0.1:8080 you@my-server
```

Passkeys are tied to the site's address. If you move from `localhost` to a domain, create a new passkey on the new address (if you lose access, see [Maintenance](#maintenance)).

## Maintenance

- **Backup**: everything lives in `./data` (settings, encryption key, database, Library, Suwayomi data). Stop the stack and copy the folder:
  ```bash
  docker compose down && cp -a data data-backup-$(date +%F) && docker compose up -d
  ```
  Keep `data/app/secret.key` with the database: without it, the SMTP password and Dropbox access can no longer be decrypted and must be entered again.
- **Update**:
  ```bash
  git pull && docker compose up -d --build
  ```
  The database upgrades itself on start.
- **Lost access** (passkey deleted, device lost): the command below revokes every passkey and session, then prints a new setup code in the logs.
  ```bash
  docker compose exec app kamome reset-auth
  ```
- **Time zone and port**: set `TZ` and `APP_PORT` in `.env` (see `.env.example`).
- **Memory**: KCC converts images with 3 processes in parallel. Only raise `KAMOME_KCC_WORKERS` if the app container's memory limit (`mem_limit` in `compose.yaml`) allows it.
- **Uninstall**: `docker compose down`, then delete the project folder (including `./data` if you don't keep your Library).

## Troubleshooting

**The Kindle receives nothing.** First check that the sender address is in Amazon's approved e-mail list: it almost always is the cause. Use *Test sending to Kindle* in *Settings › E-mail*, and read the job's log in *Activity*. Amazon can take a few minutes to deliver, and the Kindle must be on Wi-Fi.

**A volume wasn't e-mailed.** It is over the maximum size: it is in the Library. Download the *Kindle (AZW3)* version and copy it over USB.

**The setup code expired.** `docker compose restart app`, then read the logs again.

**A passkey can't be created or used.** The address must be HTTPS, or `localhost`. See [Running kamome on a server](#running-kamome-on-a-server).

**The Kobo has no Dropbox menu.** Your model doesn't offer it, or isn't up to date: copy books over USB (*Kobo* button in the Library).

**"Dropbox is linked, but the folder is missing".** First link the Kobo to Dropbox from the e-reader (point 1 of the Dropbox step), then click *Check*.

**A search finds nothing.** Check that at least one extension is installed (*Settings › Sources*), and try the title alone, without volume or chapter. A protected source may need FlareSolverr turned on.

**A job stays on "download" for a long time.** Some sources are slow; after 30 minutes the job fails and can be retried from *Activity*.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md). All tooling runs in a container: no Python needed on your machine.

```bash
docker compose -f compose.dev.yaml run --rm dev sh -c "uv run ruff format . && uv run ruff check . && uv run mypy && uv run pytest -q"
```

Design decisions are recorded in [docs/adr](docs/adr).

## Disclaimer

kamome is an independent tool. It is not affiliated with Amazon, Kobo, Dropbox, MangaDex, Suwayomi, KCC or calibre. It does not provide, name or recommend any source or extension repository. What you download, and from where, is your responsibility. Respect copyright and the terms of the services you use, and support official releases.

## License

[MIT](LICENSE)
