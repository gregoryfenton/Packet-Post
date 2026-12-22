# Packet Post and LinBPQ setup guide

This guide covers a Linux desktop running Packet Post and a LinBPQ node running the mail server. The two can be on the same computer or on separate computers. Examples use `node.example.org`, `G0EXM` for the operator and `GB7EXM` for the BBS. Substitute your own values throughout.

## 1. What you need

On the desktop, use Python 3.10 or later with Tkinter and SQLite. Ubuntu and Debian provide these through `python3` and `python3-tk`. Packet Post's optional B2F helper is included in the `.deb`; building from source requires Go 1.26 or later. Go is unnecessary after the helper is built.

On the node, run LinBPQ with its mail server and a Telnet driver configured. You need a LinBPQ login mapped to your callsign, a corresponding BBS user record, and a route into the BBS. For B2F attachments, the Telnet driver also needs a separate FBB port and the BBS user needs B2-capable forwarding enabled. The client must be able to reach the configured host and ports through your existing network arrangement.

| Service | Example port | Used for |
| --- | --- | --- |
| `TCPPORT` | 8010 | Interactive BBS commands and ordinary text mail |
| `FBBPORT` | 8011 | Transparent TCP for B2F messages and attachments |
| `HTTPPORT` | 8080 | LinBPQ web management, used by the sysop |
| SMTP / POP3 | Site-specific | Optional alternative attachment transport |

The port numbers are examples. Use the values configured on your node. The HTTP port is for LinBPQ management and is not entered as the Packet Post mail port.

## 2. Configure the LinBPQ node

### Enable the mail application

In `bpq32.cfg`, ensure the mail server starts with LinBPQ. The usual Linux configuration includes `LINMAIL`; LinBPQ also supports starting with the `mail` command-line argument. Check the BBS configuration in the web interface under **Mail Management → Configuration**. Set the BBS callsign, sysop callsign, hierarchical route and BBS application number to the values for your station.

The node must have an application that enters the mail server. If your existing `BBS` command works at the node prompt, keep it. A typical application entry uses application number 1. The BBS application number in mail configuration should match it.

### Check the Telnet driver

The following is an illustrative excerpt for a node that enters the BBS with the `BBS` command. Merge the relevant lines into the existing configuration; preserve the node's actual port number, callsigns, users and other applications. Replace the example password with the password chosen for the account.

```ini
LINMAIL

PORT
  PORTNUM=1
  ID=Telnet
  DRIVER=TELNET
  CONFIG
  TCPPORT=8010
  FBBPORT=8011
  HTTPPORT=8080
  MAXSESSIONS=8
  LOGINPROMPT=Callsign/User:
  PASSWORDPROMPT=Password:
  USER=packetuser,REPLACE_WITH_PASSWORD,G0EXM
ENDPORT

APPLICATION 1,BBS,,GB7EXM-2,EXBBS,255
```

`USER` maps the login name and password to the operator callsign. Login names and passwords are case-sensitive. The example leaves the automatic application field empty so Packet Post can issue `BBS` after login. If the login already enters the BBS directly, use Packet Post's **Enter BBS through node command** option accordingly.

`TCPPORT` and `FBBPORT` must be different when both are enabled. LinBPQ uses `FBBPORT` for transparent TCP, which preserves the binary B2F data. Set it to your chosen port and enter the same value in Packet Post. The raw FBB listener can be silent during login, so Packet Post sends the credentials and then the BBS command. Do not point the B2F setting at the ordinary terminal port.

Apply configuration changes using the normal LinBPQ procedure for your installation. Confirm that the BBS is running and that the configured terminal login reaches its prompt.

### Configure the BBS user

In the LinBPQ web interface open **Mail Management → Users** and select the callsign used by the Telnet login. Create the BBS user record if needed.

- For a personal client using B2F, enable **RMS Express User** if the user is not a BBS. LinBPQ uses this flag to advertise B2 support.
- For a genuine forwarding BBS, the alternative is **BBS** with B2 enabled in its forwarding configuration. LinBPQ advises against setting both BBS and RMS Express User for the same user.
- Check the user’s home BBS and routing information where appropriate for your network. Use **Allow Sending Bulls** only if that user should send bulletins.
- If you use SMTP or POP3 instead, configure the corresponding mail-server ports and user passwords in LinBPQ. These are optional for B2F. The Telnet login and BBS mail user settings are separate records.

LinBPQ can mark messages forwarded or remove personal messages selected for forwarding. Review the user and forwarding settings before enabling automatic B2F reception. Test with a message you can safely receive and retain locally.

## 3. Install Packet Post

### Run from source

On Ubuntu or Debian, install the desktop prerequisites if needed.

```bash
sudo apt install python3 python3-tk
cd /path/to/Packet-Post
python3 -m pmmlinux
```

Ordinary text mail works without the B2F helper. To use B2F attachments from a source checkout, build the helper with Go 1.26 or later.

```bash
./b2f-helper/build.sh
```

You can then run `python3 -m pmmlinux` as usual. The optional `./install-desktop.sh` adds a desktop launcher for this checkout.

### Install the Debian package

If you have a package built for your computer’s architecture, install it from its directory.

```bash
sudo apt install ./packet-post_1.0.0rc1_amd64.deb
```

The package includes the B2F helper and desktop launcher. If building the package yourself, run `./build-deb.sh` from the source checkout. The result is placed in `dist/`.

## 4. Set up the client

On first launch, the setup wizard asks for the host, terminal port, callsign, optional login name and password. For the example above, enter `node.example.org`, `8010`, `G0EXM` and `packetuser`. If the login name is the callsign, leave the login name blank. Password storage is optional. When enabled, the password is stored in the local database.

On the second page enter the remote BBS callsign, `GB7EXM`, and FBB port `8011`. Enable **Receive attachments via B2F during mail checks** if you accept the LinBPQ forwarding behaviour described above. Leave the connection test enabled to check the configured services after setup.

Existing installations can change these values under **Settings → Connection settings** and **Settings → B2F and attachment settings**. Leave the helper path blank when using the built-in package helper or the helper built in the checkout.

For a node that opens at a node prompt, enable **Enter BBS through node command** and use `BBS` as the command. Disable it if the login enters the BBS directly. **Advanced BBS dialogue** lets you change prompt patterns and command templates for your installation. The listing and message parsers still expect LinBPQ-style output.

## 5. Test the connection and mail

1. Open **Help → Test mail connections**. The terminal test logs in and looks for the BBS prompt. If a B2F target is configured, the FBB test does the same on the FBB port. These tests do not send or fetch mail. Configured SMTP and POP3 services are tested when selected.
2. Select **New**, enter your own callsign as the recipient, and queue a short message. Select **Send / Receive**. A BBS acceptance confirms submission to that BBS; subsequent delivery depends on routing.
3. Compose another message with a small attachment. Choose **Attach file**, then queue or send it. With B2F selected, Packet Post uses the FBB port for this message.
4. Check the Inbox and the **Files** column. Select the message and open **Attachments** to save the file. If automatic B2F reception is enabled, the ordinary mail check also attempts to retrieve complete messages.
5. Open **Mail → Last mail summary** for sent, received, skipped, deferred, queued and unconfirmed counts. Use **View → Console log** or **BBS → Session history** for additional information.

For a manual B2F exchange, use **BBS → B2F exchange**. It can send queued messages and receive available B2F mail. Confirm the exchange when prompted. A normal text read can produce a placeholder saying “Message has Attachments”; a later complete B2F copy can upgrade the local message if the BBS still offers it.

## 6. Optional settings

**Settings → Daily-use preferences** controls startup checks, periodic checks, notifications, automatic sending and POP3 retrieval. Automatic sending leaves B2F attachment messages queued for a manual exchange. The default attachment limit is 5 MiB per message.

Under **Settings → B2F and attachment settings**, select `smtp` if you want outgoing attachments sent through LinBPQ SMTP. Set the SMTP and POP3 ports in Daily-use preferences to the values configured in LinBPQ. POP3 retrieval leaves messages on the BBS. B2F reception and POP3 retrieval are configured independently.

Use **Mail → Back up database** to save local mail, attachments and settings. A backup can include a remembered password. **Restore database** first saves the current database beside it and then closes Packet Post. Restart after restoring.

## 7. Troubleshooting

| Symptom | What to check |
| --- | --- |
| Login times out | Confirm host, terminal port, login name and password. Check the Telnet `USER` mapping and whether the login enters the node or BBS directly. |
| BBS prompt times out | Check the BBS application command and mail server application number. Compare the actual prompt with **Advanced BBS dialogue**. Expert users may see a different prompt. |
| FBB test fails | Confirm `FBBPORT` is set and differs from `TCPPORT`. Check the login mapping and the BBS user’s RMS Express User or BBS/B2 configuration. |
| Proposal rejected or invalid binary block | Verify the client uses the FBB port. Check the BBS user’s B2 support and the BBS session log. Avoid resending an unconfirmed message until you have checked the BBS. |
| Message says it has attachments but Files is blank | Enable B2F reception and check again. The BBS may already have forwarded or removed the message. A saved diagnostic journal can be imported via **BBS → Import B2F journal**. |
| B2F helper missing | Build it with `./b2f-helper/build.sh`, install the package, or set the helper path in B2F settings. |
| Unconfirmed send | Check the BBS for the message before resolving or requeuing it in the Outbox. An interrupted exchange may have reached the BBS. |

For a concise report, use **Help → Export diagnostic report**. It omits credentials and message content. For a detailed B2F investigation, the source checkout includes `b2f-diagnose.py` and the package provides `packet-post-diagnose`. Run either command with `--help` for options. The diagnostic sends real mail and its full wire output includes message and attachment bytes. Review it before sharing.

## References

- [LinBPQ Telnet server configuration](https://www.cantab.net/users/john.wiseman/Documents/TelnetServer.htm)
- [LinBPQ mail server configuration and user flags](https://www.cantab.net/users/john.wiseman/Documents/MailServerConfiguration.html)
- [LinBPQ PAT/B2 client support](https://www.cantab.net/users/john.wiseman/Documents/PATSupport.html)
- [Installing and running LinBPQ](https://www.cantab.net/users/john.wiseman/Documents/InstallingLINBPQ.htm)
