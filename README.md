# Meshtastic File Share

Send small files (a photo, a track, a note) between two Home Assistants over a Meshtastic mesh, from the **Mesh Chat** of the
[Meshtastic integration](https://github.com/meshtastic/home-assistant). This is an independent add-on; it is not part of the
Meshtastic project.

![A direct message with a received photo, a file being sent, and a photo attached with its estimated time](docs/chat.jpg)

## What you need

- Home Assistant 2026.12.2 or newer.
- The official Meshtastic integration, with **Mesh Chat** turned on in the options of the gateway.
- The same on the other side. Phones, the web client and nodes without this add-on ignore the packets.

## Install

It needs the official Meshtastic integration 0.10.1 or newer, with Mesh Chat turned on.

1. In HACS, add `https://github.com/rdkmedia0/meshtastic-file-share` as a custom repository of the type *Integration*,
   download it and restart Home Assistant.
2. **Settings → Devices & services → Add integration → Meshtastic File Share**, and confirm the limits. It covers every
   gateway with Mesh Chat turned on, including those you add later.
3. Reload the browser page. A direct message in Mesh Chat now has a paperclip.

### Coming from a Mesh Chat build with file transfer built in

Install the official Meshtastic integration over it, restart, and add this integration. The files, the settings, transfers that
were running and automations carry over, and it talks to gateways that still run the old build. With the old build still
installed, this integration says so and does not start.

## What to expect

- **Direct messages only.** Channels give no end-to-end acknowledgement.
- **Every chunk is confirmed.** A file travels in chunks of 200 bytes. Lost ones are repeated, a restart of either Home Assistant
  resumes where it stopped, and the finished file is checked against its SHA-256.
- **Small files.** A 32 kB file takes about 12 minutes over one hop on LongFast, and about two hours where a 10 % duty cycle
  applies (EU 868). The panel shows an estimate before you send. Photos are reduced in the browser first.
- **The receiver accepts by itself** what fits its size and storage limits. Nobody has to be watching.
- **It gives way.** A chunk waits while the channel is busier than the limit, and the sender stops after a few failed retries. The
  reason is shown under the progress bar. **Resume** continues where it stopped.
- **Files are kept with the chat** under `.storage/meshtastic.files/<gateway entry id>`, and removed with their messages.
  Administrators can delete a single message or file.

## Options

They apply to every gateway.

| Option | Default | What it does |
| --- | --- | --- |
| Largest file (kB) | 32 | Larger files are refused, incoming and outgoing (1 to 128) |
| Photos are reduced to | 320 px | The longest side; the sender can pick a smaller size in the chat |
| Chunks in flight before the other side must acknowledge | 1 | More speeds up fast presets on a good link |
| Hold back chunks while the channel is busier than (%) | 25 | 100 never holds back; raise it only on a quiet private mesh |
| Storage for files (MB) | 50 | Offers are refused once the files of the gateway reach this size |

## Events

`meshtastic_chat_file_sent` and `meshtastic_chat_file_received` carry the node, the name, size and MIME type, the path of the
stored file and its URL in Home Assistant. The URL needs a logged-in user of the chat.

## When the Meshtastic integration changes

The integration has no official way to add files to its chat, so this add-on relies on some of its internals, all in
[`bridge.py`](custom_components/meshtastic_file_share/bridge.py) and
[`file-share.js`](custom_components/meshtastic_file_share/www/file-share.js). If an update changes one of them, this integration
reports what is missing instead of starting; the rest of Mesh Chat is not affected.

## License

MIT
