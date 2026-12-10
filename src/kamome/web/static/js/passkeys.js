// Passkey (WebAuthn) ceremonies. No inline script: buttons declare what they do
//   <button data-passkey="register" data-name-input="#name">
//   <button data-passkey="login" data-next="/library">
// Errors are shown in the closest [data-passkey-error] element.
(() => {
  "use strict";

  const csrf = () => document.querySelector('meta[name="csrf-token"]')?.content ?? "";

  const b64urlToBuf = (s) => {
    const pad = "=".repeat((4 - (s.length % 4)) % 4);
    const bin = atob((s + pad).replace(/-/g, "+").replace(/_/g, "/"));
    return Uint8Array.from(bin, (c) => c.charCodeAt(0)).buffer;
  };
  const bufToB64url = (buf) => {
    let bin = "";
    for (const b of new Uint8Array(buf)) bin += String.fromCharCode(b);
    return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  };

  const parseCreation = (o) =>
    PublicKeyCredential.parseCreationOptionsFromJSON
      ? PublicKeyCredential.parseCreationOptionsFromJSON(o)
      : {
          ...o,
          challenge: b64urlToBuf(o.challenge),
          user: { ...o.user, id: b64urlToBuf(o.user.id) },
          excludeCredentials: (o.excludeCredentials || []).map((c) => ({ ...c, id: b64urlToBuf(c.id) })),
        };

  const parseRequest = (o) =>
    PublicKeyCredential.parseRequestOptionsFromJSON
      ? PublicKeyCredential.parseRequestOptionsFromJSON(o)
      : {
          ...o,
          challenge: b64urlToBuf(o.challenge),
          allowCredentials: (o.allowCredentials || []).map((c) => ({ ...c, id: b64urlToBuf(c.id) })),
        };

  const serialize = (cred) => {
    if (typeof cred.toJSON === "function") return cred.toJSON();
    const r = cred.response;
    const response = { clientDataJSON: bufToB64url(r.clientDataJSON) };
    if (r.attestationObject) {
      response.attestationObject = bufToB64url(r.attestationObject);
      response.transports = typeof r.getTransports === "function" ? r.getTransports() : [];
    } else {
      response.authenticatorData = bufToB64url(r.authenticatorData);
      response.signature = bufToB64url(r.signature);
      if (r.userHandle) response.userHandle = bufToB64url(r.userHandle);
    }
    return {
      id: cred.id,
      rawId: bufToB64url(cred.rawId),
      type: cred.type,
      response,
      authenticatorAttachment: cred.authenticatorAttachment ?? undefined,
      clientExtensionResults: cred.getClientExtensionResults(),
    };
  };

  const post = async (url, body) => {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf() },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.message || data.error || `HTTP ${res.status}`);
    return data;
  };

  const showError = (btn, message) => {
    const box = btn.closest("[data-passkey-scope]")?.querySelector("[data-passkey-error]");
    if (!box) return;
    box.textContent = message;
    box.hidden = false;
  };

  const run = async (btn) => {
    const mode = btn.dataset.passkey;
    if (!window.PublicKeyCredential || !navigator.credentials) {
      showError(btn, btn.dataset.msgUnsupported || "Passkeys are not supported by this browser.");
      return;
    }
    btn.disabled = true;
    try {
      let result;
      if (mode === "register") {
        const options = await post("/auth/register/options");
        const cred = await navigator.credentials.create({ publicKey: parseCreation(options) });
        const nameInput = btn.dataset.nameInput && document.querySelector(btn.dataset.nameInput);
        result = await post("/auth/register/verify", {
          credential: JSON.stringify(serialize(cred)),
          name: nameInput ? nameInput.value : "",
        });
      } else {
        const options = await post("/auth/login/options");
        const cred = await navigator.credentials.get({ publicKey: parseRequest(options) });
        result = await post("/auth/login/verify", {
          credential: JSON.stringify(serialize(cred)),
          next: btn.dataset.next || "/",
        });
      }
      window.location.assign(result.redirect || "/");
    } catch (err) {
      // NotAllowedError = the user cancelled or the prompt timed out.
      const cancelled = err && err.name === "NotAllowedError";
      showError(btn, cancelled ? btn.dataset.msgCancelled || err.message : err.message);
      btn.disabled = false;
    }
  };

  document.addEventListener("click", (event) => {
    const btn = event.target.closest("[data-passkey]");
    if (btn) {
      event.preventDefault();
      run(btn);
    }
  });
})();
