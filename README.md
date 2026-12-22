# Packet Post

**Release candidate 1.0.0rc1** · Linux desktop packet mail for LinBPQ.

**[Detailed setup guide](docs/SETUP.md)** covers the LinBPQ configuration, client setup, testing and troubleshooting.

Maintained by Greg M0ODZ.

![Packet Post inbox with an example attachment](docs/packet-post-inbox.png)

The screenshot uses a temporary example mailbox.

## Quick start

1. Install the Debian/Ubuntu package with `sudo apt install ./packet-post_1.0.0rc1_amd64.deb`, using the filename for your architecture, or run `./run.sh` from this checkout.
2. Complete the setup wizard with your node host, terminal port, callsign and login. For GB7ODZ the terminal and FBB ports are 8010 and 8011 respectively.
3. Enter the remote BBS callsign and enable B2F reception if your BBS supports it. LinBPQ can mark messages forwarded or remove personal messages during B2F exchange.
4. Select **Send / Receive**. Messages with attachments use the selected B2F or SMTP sending method. The **Files** column marks messages with locally available attachments.

## Build a Debian package

The native package builder requires Python, Go 1.26 or newer, and `dpkg-deb`.

```bash
./build-deb.sh
```

The package appears in `dist/`. It includes the B2F helper, desktop launcher, icons and diagnostic command. Build separately for each target architecture. Package metadata identifies Greg M0ODZ as maintainer.

## Recovery and troubleshooting

- **Mail → Back up database** saves local mail, settings and attachments. Backups may contain your remembered password. **Restore database** saves the current database first and closes the app after restoring.
- **Help → Export diagnostic report** creates a report with versions, ports and operation outcomes. It excludes credentials and message content.
- **Help → Test mail connections** checks the configured terminal, FBB and selected SMTP/POP3 services without sending or fetching mail.
- **Mail → Last mail summary** shows sent, received, skipped, deferred, queued and unconfirmed counts from the last mail operation.
- If a message shows “Message has Attachments” with no files, enable B2F reception and check again. A BBS may already have marked the message forwarded. A saved diagnostic journal can be imported through **BBS → Import B2F journal**.
- For a full wire trace, see the standalone diagnostic instructions below. Its output contains message content and attachment bytes.

See [CHANGELOG.md](CHANGELOG.md) and [RELEASE.md](RELEASE.md) for release details.

## Project backups

Before editing the source, run `python3 backup-project.py`. Each snapshot is stored under
`backups/YYYY-MM-DD/HH-MM-SS-microseconds/`. To roll back a file, copy it from the
chosen snapshot to its original project path. Previous backups and Python caches
are excluded from snapshots. Keep backups local because they can contain private data.

## Standalone B2F diagnostic

From the project directory, build the helper if needed with `./b2f-helper/build.sh`, then run

```bash
./b2f-diagnose.py --host node.example.org --port 8011 \
  --callsign M0ODZ --username greg --target GB7ODZ --to M0ODZ \
  2>&1 | tee b2f-diagnostic.log
```

Enter the FBB password when prompted. This sends one real message with a generated
256-byte attachment. Use `--attachment PATH` for your own file. The output includes
each B2F transfer chunk in hexadecimal and escaped byte notation, including message
content. The password is hidden. The script prints the location of its recovery
journal. Check the BBS before repeating an uncertain send.

A Linux desktop packet-mail client for a LinBPQ/BPQMail BBS. It provides a familiar mail workflow using Python, Tk and a local SQLite database. The Python package and legacy command remain named `pmmlinux`.

## Run

Requires Python 3.10 or later with Tkinter. On Debian or Ubuntu, install `python3-tk` if Tkinter is missing.

From this directory:

```bash
python3 -m pmmlinux
```

To add Packet Post to your desktop application menu with its custom icon, run
`./install-desktop.sh` from this directory as your desktop user. The launcher points to this checkout's `run.sh`.

Use **Settings → Operator details** to set the callsign, name, QTH, home BBS and locator shown in **Help → About Packet Post**. The configured connection callsign is used until you set a display callsign. Press F1 for the user guide.

An optional installation provides the `pmmlinux` command:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/pmmlinux
```

The installed command is also available as `packet-post`.

## Deploy over SSH

Run from the project directory on your development machine.

```bash
./deploy.sh --host node.example.org
```

The default user is `root` and the destination is `/opt/linbpq/pmmlinux`. Set
`PACKET_POST_DEPLOY_HOST` to remember the host in your environment.

```bash
./deploy.sh --host node.example.org --user root --port 22 --dest /opt/linbpq/pmmlinux
```

The script checks Python, Tk and SQLite, installs missing prerequisites using APT, DNF or YUM, and copies the project files. Existing files with the same project paths are updated. A non-root account can enter its sudo password when installation or destination access requires elevation. Run the script from a terminal to use the prompt.

On the destination, run `/opt/linbpq/pmmlinux/run.sh` from a graphical session. Deployment does not start the application.

## Connect to your node

1. Open **Settings** and enter your LinBPQ terminal host and TCP port. The initial values are `127.0.0.1:8010`; use your node's actual values.
2. Enter your callsign and password. If your terminal login name differs from your callsign, fill in **Login name**. The terminal login determines the BBS user identity.
3. Leave **Enter BBS through node command** enabled if the terminal opens at the node prompt. The default command is `BBS`. Change it if your node uses another BBS application alias. Disable the option if the terminal opens directly at the BBS.
4. Select **Send / Receive** to retrieve mail addressed to the logged-in BBS user.

The default prompt patterns match common node and BBS prompts. If your installation uses custom prompts, enter Python regular expressions matching the end of each prompt in Settings. The client expects a terminal login asking for `user:` or `Callsign :`, followed by `password:`. Custom login dialogues are not supported in this version.

## Mail workflow

- **New** opens a composer for private (P), bulletin (B), or traffic (T) messages. Save a draft or queue it for sending.
- **Send queued** transmits queued messages after confirmation. **Send / Receive** sends queued messages after confirmation and then retrieves incoming mail.
- **Reply** and **Forward** open editable compositions. The composer includes basic ICS 213 and NTS radiogram text forms.
- **Move to trash** and **Restore** affect the local copy. **Delete on BBS** explicitly kills an incoming message on the BBS after checking its BID and asking for confirmation.
- An interrupted or unconfirmed send is never automatically retried. Check the BBS before editing and requeuing it.
- The client reuses its authenticated BBS session for subsequent operations. It reconnects when the socket has closed or connection settings change.

## Daily-use tools

Use the menu bar for the following tools.

- **Settings → Daily-use preferences** controls startup and periodic checks, automatic sending during periodic checks, notifications, subject grouping, archive age and BBS listing commands. Startup checks are enabled by default. Periodic checks and automatic sending start disabled. The status bar shows the next periodic check and the connected BBS and session duration.
- **Settings → BBS profiles** saves and switches connection profiles.
- **Mail** contains the address book, reusable templates, read/unread and priority flags, unconfirmed-send resolution, printing, import/export and local housekeeping. Search and filters appear above the message list.
- In **Mail → Address book → Import from White Pages**, search by callsign, home BBS or postcode. Select the returned records to import. Existing callsigns are skipped unless **Update existing routes** or **Replace existing names and notes** is enabled. The latter replaces local notes with the White Pages postcode and QTH.
- **Settings → White Pages settings** exposes the three command templates and the response regex. Paste raw BBS lines and select **Test parser** to preview the extracted columns. The regex requires named groups `call`, `home`, `name`, `postal` and `qth`. **Restore defaults** restores LinBPQ formatting.
- **BBS** contains the bulletin browser, message-number lookup, BBS information, server housekeeping and session history. Server housekeeping requires the BBS's SYSOP privileges and can affect the whole BBS.
- **Forms → ICS 309 communications log** creates a printable log from local mail. The composer’s **Form builder** also offers ICS 213, ICS 309 and NTS fields. The NTS check counts whitespace-separated text groups.

JSON and CSV exports can be imported into the local Archive. Text export is intended for reading and printing. Printing opens a local HTML page in the default browser.

Subject grouping is a local convenience based on the subject with reply and forward prefixes removed. It does not establish a BBS conversation ID. Flags and priorities are local to this client.

Mail is stored in `~/.local/share/pmmlinux/mail.sqlite3` by default, or under `$XDG_DATA_HOME/pmmlinux` if set. Use `--database PATH` to choose another file. Connection preferences are stored in the database. The password is held in memory unless **Remember password** is enabled. Remembered passwords are stored in plaintext in the local database with owner-only file permissions. Unchecking the option and saving removes the saved password. **Show password** reveals the entry while Settings is open.

The composer describes message types and forms in its dropdowns. Enable or disable their hover hints with **Show compose hover help** in Settings.

**Ask for confirmation before actions** controls confirmation dialogs for sending, BBS deletion, form insertion and editing unconfirmed messages. Errors still appear. Disabling confirmations also skips the duplicate-send reminder when editing an unconfirmed message.

The status bar shows the connection state, Outbox count and current activity. **Offer to send Outbox messages on shutdown** controls the exit prompt. The prompt can send queued messages, exit without sending, or cancel shutdown. Unconfirmed messages remain for review.

**Advanced BBS dialogue** lets you edit the regular expressions used to recognize remote prompts and acknowledgements, plus the commands sent for listing, reading, sending and deleting messages. Command templates accept `{number}`, `{kind}` and `{to}` where shown. The send acknowledgement must capture the message number as `(?P<number>...)`. Apply changes in the dialogue, then save Settings. The message header and listing parsers still expect LinBPQ formatting.

Open **View → Console log** to see local session events. Enable **Record terminal debug output** there or in Settings to include terminal exchanges. The viewer can follow the log or open it with the desktop's default text-file application. Debug output also goes to standard error when available. Passwords are redacted and outgoing message content is omitted. Received BBS responses can contain message text.

The log is stored at `$XDG_STATE_HOME/packet-post/console.txt`, defaulting to `~/.local/state/packet-post/console.txt`. It rotates at roughly 1 MB with two backups.

## Scope

This initial implementation targets LinBPQ's interactive BBS commands over a TCP terminal. It retrieves **LM** mail and reads each new message with **R**, which can mark it read on the BBS. It sends using **SP**, **SB**, and **ST**. The BBS controls routing, permissions and delivery. A confirmed submission is acceptance by the BBS, and delivery is not guaranteed.

Direct serial TNC, AX.25, AGWPE and full Outpost receipt support are outside this version. Forms produce editable text and printable pages. Packet messages may be publicly readable.

## Attachments

The composer can attach files and retain them with drafts, queued mail and sent copies. Attachments can be sent through B2F or LinBPQ SMTP. Incoming attachments can be retrieved through B2F or POP3. Normal BBS commands continue to use the existing terminal connection.

Set the SMTP and POP3 ports in Daily-use preferences to those enabled by your node’s sysop. These services use the configured host, callsign and password. The SMTP and POP3 connections must be available to the client. POP3 retrieval leaves messages on the BBS. Select a message and use **Attachments** to save files locally.

The default total attachment limit is 5 MiB per message. Outgoing filenames must use up to 50 ASCII letters, numbers, spaces, dots, underscores, hyphens or parentheses, and start with a letter or number. Actual delivery and forwarding depend on the BBS and downstream stations supporting attachments.

### B2F over the FBB connection

Build the optional helper with `./b2f-helper/build.sh`. It uses the vendored wl2k-go B2F implementation. Go 1.26 or newer is needed to build it. The resulting helper runs locally without Go. The Debian package includes the helper.

In **Settings → B2F and attachment settings**, enter the remote BBS callsign (for example `GB7ODZ`), the FBB port and choose `b2f` for attachment sending. Leave the helper path blank when using the build script in this checkout. Enable automatic B2F reception there to collect complete messages during ordinary checks. **BBS → B2F exchange** also starts a manual exchange. Sending an attachment initiates a B2F exchange after confirmation. Automatic background sends leave B2F attachments queued for a manual exchange.

The BBS must advertise B2 support for the login. LinBPQ documents configuring the user as an RMS Express user or a BBS with B2 enabled. Ask the sysop to confirm the appropriate setup. B2F can mark messages forwarded or remove personal messages from the BBS mailbox, depending on its configuration. Packet Post asks before starting a manual exchange and offers one-time consent for automatic reception. See [LinBPQ’s PAT/B2 configuration notes](https://www.cantab.net/users/john.wiseman/Documents/PATSupport.html).

For SMTP instead, select `smtp` in B2F and attachment settings. Enable **Retrieve attachments through BPQ POP3** in Daily-use preferences to fetch incoming attachments during ordinary checks. Set the SMTP and POP3 ports to those enabled on the node. These services use the configured host, callsign and password. POP3 retrieval leaves messages on the BBS.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The Python tests use a simulated BBS and cover mail handling, attachments and B2F recovery. With Go installed, run `go -C b2f-helper test -mod=vendor ./...` for a simulated binary B2F exchange. Terminal mail and a standalone B2F attachment round trip were verified on GB7ODZ. Broader live testing remains useful.

## References

- [Outpost overview](https://outpostpm.org/index.php?content=about)
- [LinBPQ BBS command implementation](https://github.com/g8bpq/linbpq/blob/master/BBSUtilities.c)
- [BPQ user and SYSOP commands](https://www.cantab.net/users/john.wiseman/Documents/BBSUserCommands.html)
- [ARRL NTS message format](https://www.arrl.org/files/file/Public%20Service/MPG104A.pdf)
