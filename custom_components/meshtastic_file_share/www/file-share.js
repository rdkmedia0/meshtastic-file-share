// SPDX-FileCopyrightText: 2026 Meshtastic File Share contributors
//
// SPDX-License-Identifier: MIT

// Adds files to the Mesh Chat panel of the Meshtastic integration: the paperclip in the composer of a direct message, and
// the bubble of a file. The panel has no way to extend it, so its methods are wrapped; when one is missing the panel is
// left alone and a file shows as the text "📎 name".

const PANEL = "meshtastic-chat-panel";
const ERR_CONNECTION_LOST = 3; // of home-assistant-js-websocket
const REQUIRED = [
  "_conversationInfo",
  "_gateway",
  "_loadGateways",
  "_onUpdate",
  "_renderList",
  "_renderMessages",
  "_renderSkeleton",
  "_renderThread",
  "_showError",
  "_updateComposer",
];

const escapeHtml = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const errorText = (error) => {
  if (error && error.error) return errorText(error.error);
  if (error && typeof error.message === "string" && error.message) return error.message;
  if (error && typeof error === "object") return error.code ? `Error: ${error.code}` : JSON.stringify(error);
  return String(error);
};

const STATUS_ICONS = {
  sending: { icon: "mdi:clock-outline", label: "Sending" },
  delivered: { icon: "mdi:check-all", label: "Delivered – acknowledged by the recipient" },
  no_ack: { icon: "mdi:help-circle-outline", label: "Sent – no acknowledgement received" },
  failed: { icon: "mdi:alert-circle-outline", label: "Failed" },
  offering: { icon: "mdi:clock-outline", label: "Waiting for the other side to accept" },
  offered: { icon: "mdi:help-circle-outline", label: "Waiting for you to accept" },
  receiving: { icon: "mdi:download", label: "Receiving" },
  received: { icon: "mdi:check-all", label: "Received" },
  cancelled: { icon: "mdi:cancel", label: "Cancelled" },
  rejected: { icon: "mdi:file-remove-outline", label: "Rejected" },
};
const IMAGE_MAX_HEIGHT = 320; // keep in step with .file-image img below
const FILE_ACTIVE = new Set(["offering", "offered", "sending", "receiving"]);
const FILE_LABELS = {
  offering: "Waiting for the other side to accept…",
  offered: "Incoming file – accept it to start the transfer",
  sending: "Sending",
  receiving: "Receiving",
  delivered: "Delivered",
  received: "Received",
  failed: "Failed",
  cancelled: "Cancelled",
  rejected: "Rejected",
};
const formatBytes = (bytes) => {
  if (bytes === null || bytes === undefined) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(bytes < 10240 ? 1 : 0)} kB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
};
const formatTransferTime = (seconds) => {
  if (seconds < 90) return `${Math.max(1, Math.round(seconds))} s`;
  if (seconds < 5400) return `${Math.round(seconds / 60)} min`;
  return `${(seconds / 3600).toFixed(1)} h`;
};
// how long a file takes on the gateway's preset: one chunk per round trip, each hop repeats the chunk on air
const transferEstimate = (files, bytes, hops) => {
  const chunks = Math.max(1, Math.ceil(bytes / (files.chunk_bytes || 200)));
  const onAir = 1 + (hops || 0);
  const perChunk =
    (files.airtime || 2.2) * ((files.gap || 1.5) + onAir * (1 + 1 / Math.max(1, files.window || 1))) + (files.overhead || 1);
  const seconds = chunks * perChunk;
  return { chunks, seconds };
};
const presetName = (preset) =>
  preset
    ? preset
        .toLowerCase()
        .split("_")
        .map((p) => p[0].toUpperCase() + p.slice(1))
        .join("")
    : "the current preset";

const STYLES = `
.attach {
  width: 28px;
  height: 28px;
  margin: -2px 6px -2px -6px;
  padding: 0;
  border: none;
  border-radius: 50%;
  background: transparent;
  color: var(--secondary-text-color);
  cursor: pointer;
  --mdc-icon-size: 22px;
  flex-shrink: 0;
}
.attach:hover:not(:disabled) { color: var(--primary-color); }
.attach:disabled { opacity: 0.4; cursor: default; }
.attach-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 0 16px 6px;
  padding: 8px 8px 8px 10px;
  border-radius: 12px;
  background: var(--secondary-background-color);
  font-size: 13px;
}
.attach-bar[hidden] { display: none; }
.attach-thumb { width: 48px; height: 48px; object-fit: cover; border-radius: 8px; flex-shrink: 0; }
.attach-icon { --mdc-icon-size: 32px; color: var(--secondary-text-color); flex-shrink: 0; }
.attach-text { flex: 1; min-width: 0; }
.attach-name { font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.attach-name span { font-weight: 400; color: var(--secondary-text-color); margin-left: 6px; }
.attach-estimate { color: var(--secondary-text-color); font-size: 12px; margin-top: 2px; }
.attach-size { display: block; margin-top: 4px; font-size: 12px; color: var(--secondary-text-color); }
.attach-size-select {
  margin-left: 4px;
  padding: 2px 4px;
  border: 1px solid var(--divider-color);
  border-radius: 6px;
  background: var(--card-background-color);
  color: var(--primary-text-color);
  font: inherit;
}
.attach-send {
  padding: 8px 16px;
  border: none;
  border-radius: 18px;
  background: var(--primary-color);
  color: var(--text-primary-color, #fff);
  font: inherit;
  font-weight: 600;
  cursor: pointer;
  flex-shrink: 0;
}
.attach-send:disabled { opacity: 0.5; cursor: default; }

/* file messages */
.bubble.has-file { width: min(320px, 100%); } /* fixed: the bubble must not follow the length of the status line */
.file { display: flex; flex-direction: column; gap: 6px; }
.file-image { display: block; margin: -2px -4px 2px; border-radius: 8px; overflow: hidden; line-height: 0; }
.file-image img { display: block; max-width: 100%; max-height: 320px; height: auto; border-radius: 8px; background: var(--secondary-background-color); }
.file-head { display: flex; align-items: center; gap: 8px; min-width: 0; }
.file-name {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: inherit;
  text-decoration: none;
  font-weight: 600;
  --mdc-icon-size: 18px;
}
a.file-name:hover { text-decoration: underline; }
.file-size { flex-shrink: 0; font-size: 12px; opacity: 0.75; }
.file-progress { height: 5px; border-radius: 3px; background: rgba(127, 127, 127, 0.25); overflow: hidden; }
.file-progress i { display: block; height: 100%; background: var(--primary-color); transition: width 0.4s ease; }
.row.out .file-progress i { background: var(--text-primary-color, #fff); }
.file-progress.offering i, .file-progress.offered i { width: 100% !important; opacity: 0.35; }
.file-progress.failed i, .file-progress.rejected i { background: var(--error-color, #db4437); }
.file-progress.cancelled i { opacity: 0.4; }
.file-state { font-size: 12px; opacity: 0.85; overflow-wrap: anywhere; min-height: 2.6em; } /* two lines, so a note does not move the buttons */
.file-actions { display: flex; gap: 8px; margin-top: 2px; }
.file-button {
  padding: 5px 12px;
  border-radius: 14px;
  border: 1px solid currentColor;
  background: transparent;
  color: inherit;
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}
.file-button.primary { background: var(--primary-color); border-color: transparent; color: var(--text-primary-color, #fff); }
.file-button:disabled { opacity: 0.5; cursor: default; }
.row.out .file-button { border-color: rgba(255, 255, 255, 0.7); }
.delete-button:hover { color: var(--error-color, #db4437); }
`;

const ATTACH_BUTTON = `
  <button type="button" class="attach" data-action="attach" aria-label="Send a file" title="Send a file" hidden>
    <ha-icon icon="mdi:paperclip"></ha-icon>
  </button>
  <input type="file" class="file-input" hidden>`;

// the methods added to the panel
class FileMethods {
  async _prepareAttachment(file) {
    const gateway = this._gateway();
    const info = gateway && this._conversationInfo(gateway, this._conversation);
    if (!gateway || !gateway.files || !info || info.kind !== "node") return;
    const files = gateway.files;
    let bytes;
    let mime = file.type || "";
    let name = file.name || "file";
    let preview = null;
    let source = null;
    const maxPx = files.image_max_px || 320;
    try {
      if (mime.startsWith("image/")) {
        const reduced = await this._reduceImage(file, maxPx);
        source = file;
        bytes = reduced.bytes;
        mime = reduced.mime;
        preview = reduced.url;
        if (!/\.jpe?g$/i.test(name)) name = `${name.replace(/\.[^.]+$/, "")}.jpg`;
      } else {
        bytes = new Uint8Array(await file.arrayBuffer());
      }
    } catch (err) {
      this._showError(`Could not read the file: ${errorText(err)}`);
      return;
    }
    if (bytes.length > files.max_bytes) {
      this._showError(`The file is ${formatBytes(bytes.length)}; this gateway sends files up to ${formatBytes(files.max_bytes)}.`);
      return;
    }
    if (!bytes.length) {
      this._showError("The file is empty.");
      return;
    }
    this._attachment = {
      entryId: gateway.entry_id,
      conversation: this._conversation,
      name,
      mime,
      bytes,
      preview,
      source,
      maxPx,
      hops: info.hops_away || 0,
    };
    this._renderAttachment();
    this._updateComposer();
  }

  // the sender picks how big a photo goes out: the original is encoded again at the chosen size
  async _resizeAttachment(maxPx) {
    const attachment = this._attachment;
    if (!attachment || !attachment.source || this._sending || !maxPx || maxPx === attachment.maxPx) return;
    try {
      const reduced = await this._reduceImage(attachment.source, maxPx);
      if (this._attachment !== attachment) return;
      attachment.bytes = reduced.bytes;
      attachment.preview = reduced.url;
      attachment.maxPx = maxPx;
    } catch (err) {
      this._showError(`Could not resize the photo: ${errorText(err)}`);
    }
    this._renderAttachment();
  }

  // draw the photo smaller onto a canvas and re-encode it as JPEG: a phone photo becomes a few kB
  async _reduceImage(file, maxPx) {
    const url = URL.createObjectURL(file);
    try {
      const image = await new Promise((resolve, reject) => {
        const img = new Image();
        img.onload = () => resolve(img);
        img.onerror = () => reject(new Error("not an image the browser can decode"));
        img.src = url;
      });
      const scale = Math.min(1, maxPx / Math.max(image.naturalWidth, image.naturalHeight));
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
      canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
      canvas.getContext("2d").drawImage(image, 0, 0, canvas.width, canvas.height);
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.7));
      if (!blob) throw new Error("the image could not be encoded");
      return { bytes: new Uint8Array(await blob.arrayBuffer()), mime: "image/jpeg", url: canvas.toDataURL("image/jpeg", 0.7) };
    } finally {
      URL.revokeObjectURL(url);
    }
  }

  _renderAttachment() {
    const el = this._attachEl;
    const attachment = this._attachment;
    if (!el) return;
    if (!attachment || !this._gateway()?.files || attachment.entryId !== this._entryId || attachment.conversation !== this._conversation) {
      el.hidden = true;
      el.innerHTML = "";
      return;
    }
    const gateway = this._gateway();
    const files = gateway.files;
    const estimate = transferEstimate(files, attachment.bytes.length, attachment.hops);
    const hops = attachment.hops ? ` over ${attachment.hops} hop${attachment.hops === 1 ? "" : "s"}` : "";
    const thumb = attachment.preview
      ? `<img class="attach-thumb" src="${attachment.preview}" alt="">`
      : `<ha-icon class="attach-icon" icon="mdi:file-outline"></ha-icon>`;
    el.innerHTML = `
      ${thumb}
      <div class="attach-text">
        <div class="attach-name">${escapeHtml(attachment.name)} <span>${formatBytes(attachment.bytes.length)}</span></div>
        <div class="attach-estimate" title="One chunk per round trip on the gateway's modem preset; where a duty cycle applies (EU 868) the radio pauses and the transfer takes much longer">${
          estimate.chunks
        } packet${estimate.chunks === 1 ? "" : "s"} · about ${formatTransferTime(estimate.seconds)} on ${escapeHtml(
          presetName(files.preset)
        )}${hops}</div>
        ${this._sizePicker(attachment, files)}
      </div>
      <button type="button" class="attach-send" data-action="send-file" ${this._sending ? "disabled" : ""}>Send</button>
      <button type="button" class="icon-button" data-action="cancel-attach" aria-label="Remove the file" title="Remove the file">
        <ha-icon icon="mdi:close"></ha-icon>
      </button>`;
    el.hidden = false;
  }

  // photos only: a smaller picture is fewer packets. The gateway's photo size is the ceiling.
  _sizePicker(attachment, files) {
    if (!attachment.source) return "";
    const ceiling = files.image_max_px || 320;
    const sizes = [...new Set([64, 96, 160, 240, 320, 480, 640].filter((px) => px < ceiling).concat(ceiling))].sort((a, b) => a - b);
    const options = sizes
      .map((px) => `<option value="${px}" ${px === attachment.maxPx ? "selected" : ""}>${px} px${px === ceiling ? " (largest)" : ""}</option>`)
      .join("");
    return `<label class="attach-size">Photo size <select class="attach-size-select" ${this._sending ? "disabled" : ""}>${options}</select></label>`;
  }

  _cancelAttachment() {
    this._attachment = null;
    this._renderAttachment();
    this._updateComposer();
  }

  async _sendAttachment() {
    const attachment = this._attachment;
    if (!attachment || this._sending) return;
    let binary = "";
    for (let i = 0; i < attachment.bytes.length; i += 0x8000) {
      binary += String.fromCharCode.apply(null, attachment.bytes.subarray(i, i + 0x8000));
    }
    const key = `${attachment.entryId}|${attachment.conversation}`;
    const before = this._needsLoad?.(key) ? null : this._messages.get(key);
    const sending = { key, attachment, size: attachment.bytes.length, known: before && new Set(before.map((m) => m.id)) };
    this._unconfirmedFile = null;
    const received = new Map(); // filled by Mesh Chat after 0.10.1: message id -> the subscription that brought it
    this._arrived = received;
    this._sending = true;
    this._renderAttachment();
    this._updateComposer();
    try {
      const message = await this._hass.callWS({
        type: "meshtastic_file_share/send",
        entry_id: attachment.entryId,
        conversation: attachment.conversation,
        name: attachment.name,
        mime: attachment.mime,
        data: btoa(binary),
      });
      // stored while the panel was not subscribed: before everything that this subscription brought
      const arrived = new Set([...received.keys()].filter((id) => received.get(id) === this._subscription));
      const isMissed = !received.has(message.id);
      if (this._addSent && isMissed) this._reloads?.get(key)?.push({ kind: "sent", message, arrived }); // the history is being loaded again
      const cached = this._messages.get(key);
      if (cached && isMissed && !cached.some((m) => m.id === message.id)) {
        const index = cached.findIndex((m) => arrived.has(m.id));
        cached.splice(index < 0 ? cached.length : index, 0, message);
        if (this._entryId === attachment.entryId && this._conversation === attachment.conversation) {
          this._renderMessages({ stickToBottom: true });
        }
      }
      if (this._attachment === attachment) this._attachment = null;
    } catch (err) {
      this._showError(errorText(err));
      if ((err?.error?.code ?? err?.code) === ERR_CONNECTION_LOST && sending.known) {
        this._unconfirmedFile = sending;
        this._settleFile();
      }
    } finally {
      this._sending = false;
      this._arrived = null;
      this._renderAttachment();
      this._updateComposer();
    }
  }

  // the answer to sending was lost with the connection: the file stays attached until the conversation shows that it was sent
  _settleFile() {
    const lost = this._unconfirmedFile;
    const messages = lost && this._messages.get(lost.key);
    if (!messages) return;
    const later = messages.slice(messages.findLastIndex((m) => lost.known.has(m.id)) + 1);
    // another user of Home Assistant can send a file as well
    const user = this._hass.user?.name ?? null;
    const isSent = (m) => m.kind === "file" && m.direction === "out" && m.file?.size === lost.size && (m.sent_by ?? null) === user;
    if (!later.some(isSent)) return;
    this._unconfirmedFile = null;
    if (this._attachment !== lost.attachment) return;
    if (this._errorEl) this._errorEl.hidden = true;
    this._cancelAttachment();
  }

  async _fileAction(action, id) {
    const gateway = this._gateway();
    if (!gateway || !gateway.files) return;
    const type = action === "file-resume" ? "meshtastic_file_share/resume" : "meshtastic_file_share/cancel";
    const request = { type, entry_id: gateway.entry_id, message_id: id };
    const button = this._messagesEl.querySelector(`[data-action="${action}"][data-id="${id}"]`);
    if (button) button.disabled = true;
    try {
      await this._hass.callWS(request);
    } catch (err) {
      this._showError(errorText(err));
      if (button) button.disabled = false;
    }
  }

  // the bubble of a file message: name and size, a thumbnail for images, progress while it travels, and what
  // the user can do about it
  _fileHtml(m, gateway) {
    const file = m.file || {};
    const outgoing = m.direction === "out";
    const active = FILE_ACTIVE.has(m.status);
    const done = m.status === "delivered" || m.status === "received";
    const total = file.chunk_count || 0;
    const sent = Math.min(file.chunks_done || 0, total);
    const showImage = file.image && file.url && (outgoing || done);
    const link = file.url && (outgoing || done);

    let body = "";
    if (showImage) {
      // the file view needs authentication, which a plain link or image cannot send: _signFileLinks swaps in a signed URL
      // the thread is rebuilt on every progress update: an image that remembers its size and signed URL keeps its
      // frame instead of collapsing and growing back
      const size = this._imageSizes && this._imageSizes.get(file.url);
      const signed = this._signed && this._signed.get(file.url);
      const src = signed && signed.until > Date.now() ? ` src="${escapeHtml(signed.url)}"` : "";
      let style = "";
      if (size) {
        const scale = Math.min(1, IMAGE_MAX_HEIGHT / size.h);
        style = ` style="width:${Math.round(size.w * scale)}px;aspect-ratio:${size.w} / ${size.h}"`;
      }
      body += `<a class="file-image" data-file-url="${escapeHtml(file.url)}" target="_blank" rel="noopener"><img data-file-src="${escapeHtml(
        file.url
      )}"${src}${style} alt="${escapeHtml(file.name)}"></a>`;
    }
    const nameHtml = link
      ? `<a class="file-name" data-file-url="${escapeHtml(file.url)}" download="${escapeHtml(file.name)}" target="_blank" rel="noopener"><ha-icon icon="${
          file.image ? "mdi:image-outline" : "mdi:file-outline"
        }"></ha-icon>${escapeHtml(file.name)}</a>`
      : `<span class="file-name"><ha-icon icon="${file.image ? "mdi:image-outline" : "mdi:file-outline"}"></ha-icon>${escapeHtml(file.name)}</span>`;
    body += `<div class="file-head">${nameHtml}<span class="file-size">${formatBytes(file.size)}</span></div>`;

    if (active || m.status === "failed" || m.status === "rejected" || m.status === "cancelled") {
      const percent = total ? Math.round((sent / total) * 100) : 0;
      let line = FILE_LABELS[m.status] || m.status;
      if ((m.status === "sending" || m.status === "receiving") && total) {
        line += ` ${sent} / ${total}`;
        // the pace measured so far beats the estimate made before the first chunk
        const left = total - sent;
        const seconds = file.seconds_per_chunk ? file.seconds_per_chunk * left : file.estimate_seconds * (left / total);
        if (seconds && left > 0) line += ` · about ${formatTransferTime(seconds)} left`;
      }
      if (file.note) line += ` · ${file.note}`;
      if (file.error) line += `: ${file.error}`;
      body += `<div class="file-progress ${escapeHtml(m.status)}"><i style="width:${percent}%"></i></div>`;
      body += `<div class="file-state">${escapeHtml(line)}</div>`;
    }

    let actions = "";
    if (active) {
      actions = `<button type="button" class="file-button" data-action="file-cancel" data-id="${escapeHtml(m.id)}">Cancel</button>`;
    }
    // a file that did not arrive stays on the gateway: the sender can offer it again and carry on where it stopped
    if (outgoing && file.url && ["failed", "cancelled", "rejected"].includes(m.status)) {
      const resumable = sent > 0 && sent < total;
      actions = `<button type="button" class="file-button" data-action="file-resume" data-id="${escapeHtml(m.id)}">${
        resumable ? "Resume" : "Try again"
      }</button>`;
    }
    if (actions) body += `<div class="file-actions">${actions}</div>`;
    return `<div class="file">${body}</div>`;
  }

  async _deleteMessage(id) {
    const gateway = this._gateway();
    if (!gateway || !this._conversation) return;
    const message = (this._messages.get(`${this._entryId}|${this._conversation}`) || []).find((m) => m.id === id);
    const what = message && message.kind === "file" ? "this file" : "this message";
    // eslint-disable-next-line no-alert
    if (!window.confirm(`Delete ${what} from the history in Home Assistant? Messages on devices are not affected.`)) return;
    try {
      await this._hass.callWS({ type: "meshtastic_file_share/delete", entry_id: gateway.entry_id, conversation: this._conversation, message_id: id });
    } catch (err) {
      this._showError(errorText(err));
    }
  }

  // a signed URL for a file of the chat, valid for an hour and reused while it is
  async _signedFileUrl(path) {
    this._signed = this._signed || new Map();
    const cached = this._signed.get(path);
    if (cached && cached.until > Date.now()) return cached.url;
    const result = await this._hass.callWS({ type: "auth/sign_path", path, expires: 3600 });
    this._signed.set(path, { url: result.path, until: Date.now() + 3000 * 1000 });
    return result.path;
  }

  _signFileLinks(root, keepAtBottom) {
    for (const el of root.querySelectorAll("[data-file-url], img[data-file-src]")) {
      const image = el.tagName === "IMG";
      const path = image ? el.dataset.fileSrc : el.dataset.fileUrl;
      this._signedFileUrl(path).then(
        (url) => {
          if (!el.isConnected) return;
          if (image) {
            this._imageSizes = this._imageSizes || new Map();
            const remember = () => {
              if (el.naturalWidth) this._imageSizes.set(path, { w: el.naturalWidth, h: el.naturalHeight });
            };
            if (el.complete && el.naturalWidth && el.getAttribute("src") === url) {
              remember(); // already drawn from the cache: nothing moves
              return;
            }
            el.addEventListener("load", remember, { once: true });
            // a thumbnail that loads late makes the thread taller: stay at the bottom if that is where the user is
            if (keepAtBottom) el.addEventListener("load", () => (root.scrollTop = root.scrollHeight), { once: true });
            if (el.getAttribute("src") !== url) el.src = url;
          } else el.href = url;
        },
        () => {}
      );
    }
  }

  // ---------- what connects them to the panel ----------

  // which gateways send files, and with which limits
  async _loadFileGateways() {
    let gateways = {};
    try {
      gateways = await this._hass.callWS({ type: "meshtastic_file_share/gateways" });
    } catch (err) {
      // the add-on is not running
    }
    if (JSON.stringify(gateways) === JSON.stringify(this._fileGateways)) return;
    this._fileGateways = gateways;
    this._updateComposer();
    this._renderAttachment();
    this._renderMessages();
  }

  // puts the paperclip, the bar of the attached file and their handlers into the panel, once
  _addFileControls() {
    const root = this.shadowRoot;
    const form = root?.querySelector("form.composer");
    if (!form || this._attachEl?.isConnected) return;
    const style = document.createElement("style");
    style.textContent = STYLES;
    root.append(style);
    form.querySelector(".composer-field").insertAdjacentHTML("afterbegin", ATTACH_BUTTON);
    form.insertAdjacentHTML("beforebegin", '<div class="attach-bar" hidden></div>');
    this._attachButton = form.querySelector(".attach");
    this._fileInput = form.querySelector(".file-input");
    this._attachEl = form.previousElementSibling;

    this._attachButton.addEventListener("click", () => this._fileInput.click());
    this._fileInput.addEventListener("change", () => {
      const file = this._fileInput.files && this._fileInput.files[0];
      this._fileInput.value = "";
      if (file) this._prepareAttachment(file);
    });
    this._attachEl.addEventListener("click", (ev) => {
      const action = ev.target.closest("[data-action]");
      if (!action) return;
      if (action.dataset.action === "send-file") this._sendAttachment();
      else if (action.dataset.action === "cancel-attach") this._cancelAttachment();
    });
    this._attachEl.addEventListener("change", (ev) => {
      if (ev.target.classList.contains("attach-size-select")) this._resizeAttachment(Number(ev.target.value));
    });
    this._messagesEl.addEventListener("click", (ev) => {
      const remove = ev.target.closest("[data-action=delete]");
      if (remove) this._deleteMessage(remove.dataset.id);
      const fileAction = ev.target.closest("[data-action=file-cancel], [data-action=file-resume]");
      if (fileAction) this._fileAction(fileAction.dataset.action, fileAction.dataset.id);
    });
  }

  // the messages as the panel draws them, with the bubbles of the files and a delete button
  _withFiles(html) {
    const gateway = this._gateway();
    const messages = this._messages.get(`${this._entryId}|${this._conversation}`) || [];
    const canDelete = !!this._fileGateways?.[this._entryId] && !!this._hass.user?.is_admin;
    if (!gateway || !(canDelete || messages.some((m) => m.kind === "file"))) return html;
    const byId = new Map(messages.map((m) => [m.id, m]));
    const template = document.createElement("template");
    template.innerHTML = html;
    for (const row of template.content.querySelectorAll("[data-message]")) {
      const m = byId.get(row.dataset.message);
      const bubble = row.querySelector(".bubble");
      if (!m || !bubble) continue;
      const outgoing = m.direction === "out";
      if (canDelete) {
        const button = `<button class="reply-button delete-button" data-action="delete" data-id="${escapeHtml(
          m.id
        )}" aria-label="Delete" title="Delete this entry"><ha-icon icon="mdi:delete-outline"></ha-icon></button>`;
        if (outgoing) (row.querySelector(".reply-button") || bubble).insertAdjacentHTML("beforebegin", button);
        else row.insertAdjacentHTML("beforeend", button);
      }
      if (m.kind !== "file" || !m.file) continue;
      bubble.classList.add("has-file");
      const text = bubble.querySelector(".text");
      if (text) text.outerHTML = this._fileHtml(m, gateway);
      // the state of an incoming file matters as much as of a sent one
      const footer = bubble.querySelector(".footer");
      footer?.querySelector(".status")?.remove();
      if (footer && (outgoing || m.status !== "received")) {
        const status = STATUS_ICONS[m.status] || (outgoing ? STATUS_ICONS.sending : STATUS_ICONS.receiving);
        const label = escapeHtml(m.error ? `${status.label}: ${m.error}` : status.label);
        footer.insertAdjacentHTML(
          "beforeend",
          `<ha-icon class="status ${escapeHtml(m.status)}" icon="${status.icon}" title="${label}" aria-label="${label}"></ha-icon>`
        );
      }
    }
    return template.innerHTML;
  }

  // a message deleted here or in another browser
  _onDeleted(update) {
    const key = `${update.entry_id}|${update.conversation}`;
    const gateway = this._gateways.find((g) => g.entry_id === update.entry_id);
    const cached = this._messages.get(key);
    const message = update.message;
    this._reloads?.get(key)?.push(update); // the history is being loaded again
    if (cached) {
      const index = cached.findIndex((m) => m.id === message.id);
      if (index >= 0) cached.splice(index, 1);
    }
    const summary = gateway?.conversations[update.conversation];
    const last = cached && cached[cached.length - 1];
    if (summary && last) {
      // Mesh Chat after 0.10.1 shows a conversation as unread from this; the message can be older than the loaded ones
      const isLastIncoming = summary.last_in_ts === message.ts;
      gateway.conversations[update.conversation] = {
        ts: last.ts,
        text: last.text,
        direction: last.direction,
        from_short: last.from_short,
        count: Math.max(0, summary.count - 1),
        last_in_ts: isLastIncoming ? cached.findLast((m) => m.direction === "in")?.ts ?? null : summary.last_in_ts,
      };
    } else if (summary && cached && !cached.length) {
      delete gateway.conversations[update.conversation];
    } else if (summary) {
      this._loadGateways(); // not opened here yet, so only Home Assistant knows what the last message is now
    }
    this._renderList();
    if (update.entry_id === this._entryId && update.conversation === this._conversation) this._renderMessages();
  }
}

function addFiles(panel) {
  const target = panel.prototype;
  const added = Object.getOwnPropertyNames(FileMethods.prototype).filter((name) => name !== "constructor");
  if (added.some((name) => name in target)) return; // a build of Mesh Chat with files of its own
  const missing = REQUIRED.filter((name) => typeof target[name] !== "function");
  if (missing.length) {
    console.warn(`Meshtastic File Share does not fit this version of Mesh Chat. Missing: ${missing.join(", ")}`);
    return;
  }
  for (const name of added) Object.defineProperty(target, name, Object.getOwnPropertyDescriptor(FileMethods.prototype, name));

  const wrap = (name, wrapper) => {
    const original = target[name];
    target[name] = function (...args) {
      return wrapper.call(this, (...changed) => original.apply(this, changed.length ? changed : args), ...args);
    };
  };

  const hasHtmlStep = typeof target._setMessagesHtml === "function"; // not in Mesh Chat 0.10.1

  wrap("_renderSkeleton", function (original) {
    const result = original();
    this._addFileControls();
    return result;
  });
  wrap("_loadGateways", async function (original) {
    const result = await original();
    this._loadFileGateways();
    return result;
  });
  wrap("_onUpdate", function (original, update) {
    if (update.kind === "deleted") return this._onDeleted(update);
    // Mesh Chat 0.10.1 goes to the end on every update; the progress of a file must not take the reader there
    this._isFileProgress = update.kind === "update" && update.message?.kind === "file";
    const result = original();
    this._isFileProgress = false;
    // Mesh Chat 0.10.1 does not load the gateways again by itself
    if (update.kind === "gateway") this._loadFileGateways();
    return result;
  });
  if (target._applyUpdate) {
    wrap("_applyUpdate", function (original, messages, update) {
      if (update.kind !== "deleted") return original();
      const index = messages.findIndex((m) => m.id === update.message.id);
      if (index >= 0) messages.splice(index, 1);
      return undefined;
    });
  }
  if (hasHtmlStep) {
    wrap("_setMessagesHtml", function (original, html) {
      return original(this._withFiles(html));
    });
  }
  wrap("_renderMessages", function (original, { stickToBottom = false } = {}) {
    this._settleFile();
    const scroller = this._messagesEl;
    const top = scroller?.scrollTop;
    const toBottom = (stickToBottom && !this._isFileProgress) || (scroller && scroller.scrollHeight - top - scroller.clientHeight < 80);
    const result = original();
    if (scroller && !hasHtmlStep) {
      scroller.innerHTML = this._withFiles(scroller.innerHTML);
      scroller.scrollTop = toBottom ? scroller.scrollHeight : top;
    }
    if (scroller) this._signFileLinks(scroller, scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 80);
    return result;
  });
  wrap("_renderThread", function (original) {
    const result = original();
    this._renderAttachment();
    return result;
  });
  wrap("_updateComposer", function (original) {
    const result = original();
    this._addFileControls();
    for (const gateway of this._gateways) gateway.files = this._fileGateways?.[gateway.entry_id];
    if (!this._attachButton) return result;
    const canAttach = !this._textarea.disabled && !!this._gateway()?.files && !!this._conversation?.startsWith("node:");
    this._attachButton.hidden = !canAttach;
    this._attachButton.disabled = !canAttach || !!this._attachment;
    return result;
  });
}

customElements.whenDefined(PANEL).then(() => addFiles(customElements.get(PANEL)));
