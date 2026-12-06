/* Orvel Owner pages: member labels decrypted in the browser, and small page helpers.
 *
 * The scheme matches the app's core/orvel_members.py (Phase 8 step 4):
 *   key   = HKDF-SHA256(ikm = the business number normalised: 20 characters, upper case,
 *                       no dashes or spaces, as ASCII; salt = none (32 zero bytes);
 *                       info = "orvel label v1"; 32 bytes)
 *   label = base64url-without-padding(12-byte nonce || AES-256-GCM ciphertext and tag),
 *           no associated data, UTF-8 text.
 *
 * The business name is encrypted the same way.
 *
 * The website password (docs/PHASE8_ACCOUNTS.md, step 5b; the app's core/orvel_website.py):
 *   bits      = PBKDF2-HMAC-SHA256(password, NFC, as UTF-8;
 *                                  salt = "orvel website v1\n" + the 10-digit business ID;
 *                                  600 000 rounds; 64 bytes)
 *   wrap key  = bits[0:32], kept in this tab only
 *   proof     = bits[32:64], what the server checks
 *   wrapped   = base64url(12-byte nonce || AES-256-GCM(wrap key, the 32-byte label key,
 *                         associated data "orvel label key v1"))
 *
 * The server only ever holds ciphertext and a hash of the proof. The business number and the
 * password are never stored here: only the keys derived from them, in this tab's
 * sessionStorage, cleared on sign-out.
 * Loads in browsers (window.OrvelLabels) and in Node (require) for the tests.
 */
(function () {
  "use strict";

  const subtle = globalThis.crypto.subtle;
  const STORAGE = "orvel-label-key";
  const WRAP_STORAGE = "orvel-wrap-key";
  const INFO = new TextEncoder().encode("orvel label v1");
  const WRAP_AAD = new TextEncoder().encode("orvel label key v1");
  const WEBSITE_SALT = "orvel website v1\n";
  const WEBSITE_ROUNDS = 600000;
  const MIN_PASSWORD = 10;
  const NUMBER = /^B[0-9A-HJKMNP-TV-Z]{19}$/;

  function normalise(text) {
    const cleaned = String(text || "")
      .replace(/[\s-]/g, "")
      .toUpperCase()
      .replace(/[IL]/g, "1")
      .replace(/O/g, "0");
    if (!NUMBER.test(cleaned)) throw new Error("Not a business number");
    return cleaned;
  }

  function b64urlEncode(bytes) {
    let binary = "";
    new Uint8Array(bytes).forEach((b) => (binary += String.fromCharCode(b)));
    return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }

  function b64urlDecode(text) {
    if (!/^[A-Za-z0-9_-]*$/.test(text)) throw new Error("Not base64url");
    const padded = text.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((text.length + 3) % 4);
    const binary = atob(padded);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    return bytes;
  }

  async function labelKey(businessNumber) {
    const ikm = new TextEncoder().encode(normalise(businessNumber));
    const base = await subtle.importKey("raw", ikm, "HKDF", false, ["deriveBits"]);
    const bits = await subtle.deriveBits(
      { name: "HKDF", hash: "SHA-256", salt: new Uint8Array(0), info: INFO },
      base,
      256
    );
    return b64urlEncode(bits);
  }

  async function decrypt(keyB64, label) {
    const raw = b64urlDecode(label);
    if (raw.length < 12 + 16) throw new Error("Label too short");
    const key = await subtle.importKey("raw", b64urlDecode(keyB64), "AES-GCM", false, ["decrypt"]);
    const plain = await subtle.decrypt({ name: "AES-GCM", iv: raw.slice(0, 12) }, key, raw.slice(12));
    return new TextDecoder("utf-8", { fatal: true }).decode(plain);
  }

  function businessIdDigits(text) {
    return String(text || "").replace(/[\s-]/g, "");
  }

  async function websiteKeys(password, businessId) {
    const encoder = new TextEncoder();
    const base = await subtle.importKey(
      "raw",
      encoder.encode(String(password).normalize("NFC")),
      "PBKDF2",
      false,
      ["deriveBits"]
    );
    const bits = new Uint8Array(
      await subtle.deriveBits(
        {
          name: "PBKDF2",
          hash: "SHA-256",
          salt: encoder.encode(WEBSITE_SALT + businessIdDigits(businessId)),
          iterations: WEBSITE_ROUNDS,
        },
        base,
        512
      )
    );
    return { wrapKey: b64urlEncode(bits.slice(0, 32)), proof: b64urlEncode(bits.slice(32)) };
  }

  async function seal(keyB64, plain, aad) {
    const nonce = globalThis.crypto.getRandomValues(new Uint8Array(12));
    const key = await subtle.importKey("raw", b64urlDecode(keyB64), "AES-GCM", false, ["encrypt"]);
    const params = aad ? { name: "AES-GCM", iv: nonce, additionalData: aad } : { name: "AES-GCM", iv: nonce };
    const sealed = new Uint8Array(await subtle.encrypt(params, key, plain));
    const out = new Uint8Array(12 + sealed.length);
    out.set(nonce);
    out.set(sealed, 12);
    return b64urlEncode(out);
  }

  async function encrypt(keyB64, text) {
    return seal(keyB64, new TextEncoder().encode(text), null);
  }

  async function wrapLabelKey(wrapKeyB64, labelKeyB64) {
    return seal(wrapKeyB64, b64urlDecode(labelKeyB64), WRAP_AAD);
  }

  async function unwrapLabelKey(wrapKeyB64, wrappedB64) {
    const raw = b64urlDecode(wrappedB64);
    if (raw.length !== 12 + 32 + 16) throw new Error("Not a wrapped key");
    const key = await subtle.importKey("raw", b64urlDecode(wrapKeyB64), "AES-GCM", false, ["decrypt"]);
    const plain = await subtle.decrypt(
      { name: "AES-GCM", iv: raw.slice(0, 12), additionalData: WRAP_AAD },
      key,
      raw.slice(12)
    );
    return b64urlEncode(plain);
  }

  const api = {
    normalise,
    labelKey,
    decrypt,
    encrypt,
    websiteKeys,
    wrapLabelKey,
    unwrapLabelKey,
    b64urlEncode,
    b64urlDecode,
  };

  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else globalThis.OrvelLabels = api;

  if (typeof document === "undefined") return;

  function stored(name = STORAGE) {
    try {
      return sessionStorage.getItem(name);
    } catch (error) {
      return null;
    }
  }

  function store(key, name = STORAGE) {
    try {
      if (key) sessionStorage.setItem(name, key);
      else sessionStorage.removeItem(name);
    } catch (error) {
      // No storage (private window, blocked): names show only until the page changes.
    }
  }

  function forgetKeys() {
    store(null);
    store(null, WRAP_STORAGE);
  }

  async function showName(key) {
    for (const element of document.querySelectorAll("[data-name]")) {
      try {
        const name = await decrypt(key, element.dataset.name);
        if (element.tagName === "INPUT") element.value = name;
        else element.textContent = name;
        element.classList.add("decrypted");
      } catch (error) {
        // another key, or damaged: leave the placeholder
      }
    }
  }

  function working(form) {
    const note = form.querySelector("[data-working]");
    if (note) note.hidden = false;
    form.querySelectorAll("button").forEach((button) => (button.disabled = true));
  }

  async function setPasswordForm(form) {
    const source = form.dataset.numberFrom && document.getElementById(form.dataset.numberFrom);
    let key = null;
    try {
      key = source ? await labelKey(source.textContent) : stored();
    } catch (error) {
      key = null;
    }
    if (key) await showName(key);
    const problem = form.querySelector("[data-password-error]");
    const say = (text) => {
      problem.textContent = text;
      problem.hidden = !text;
    };
    form.addEventListener("submit", async (event) => {
      if (form.dataset.handled) return;
      event.preventDefault();
      const first = form.querySelector("#new-password");
      const second = form.querySelector("#new-password-again");
      if (first.value.length < MIN_PASSWORD) return say(`Use at least ${MIN_PASSWORD} characters.`);
      if (first.value !== second.value) return say("The two passwords aren't the same.");
      if (!key) return say("This page lost the business number. Start again from Set or reset.");
      say("");
      working(form);
      const businessId = form.querySelector("[data-business-id]").dataset.businessId;
      const keys = await websiteKeys(first.value, businessId);
      const name = form.querySelector("#business-name").value.trim();
      form.elements.proof.value = keys.proof;
      form.elements.wrapped_key.value = await wrapLabelKey(keys.wrapKey, key);
      form.elements.label.value = name ? await encrypt(key, name) : "";
      store(key);
      store(keys.wrapKey, WRAP_STORAGE);
      first.value = second.value = "";
      form.dataset.handled = "1";
      form.submit();
    });
  }

  async function showLabels(key) {
    let shown = 0;
    let failed = 0;
    for (const element of document.querySelectorAll("[data-label]")) {
      try {
        element.textContent = await decrypt(key, element.dataset.label);
        element.classList.add("decrypted");
        shown++;
      } catch (error) {
        failed++;
      }
    }
    return { shown, failed };
  }

  async function start() {
    document.querySelectorAll("form[data-password-sign-in]").forEach((form) => {
      form.addEventListener("submit", async (event) => {
        if (form.dataset.handled) return;
        event.preventDefault();
        const password = form.querySelector("input[type=password]");
        working(form);
        forgetKeys();
        const keys = await websiteKeys(password.value, form.elements.business_id.value);
        form.elements.proof.value = keys.proof;
        store(keys.wrapKey, WRAP_STORAGE);
        password.value = "";
        form.dataset.handled = "1";
        form.submit();
      });
    });

    for (const form of document.querySelectorAll("form[data-set-password]")) {
      await setPasswordForm(form);
    }

    document.querySelectorAll("form[data-reset-number]").forEach((form) => {
      form.addEventListener("submit", async (event) => {
        if (form.dataset.handled) return;
        event.preventDefault();
        try {
          store(await labelKey(form.querySelector("[name=business_number]").value));
        } catch (error) {
          store(null); // the server says what's wrong with the number
        }
        form.dataset.handled = "1";
        form.submit();
      });
    });

    if (document.querySelector("[data-forget-key]")) forgetKeys(); // the account was closed

    document.querySelectorAll("form[data-sign-out]").forEach((form) => {
      form.addEventListener("submit", forgetKeys);
    });

    document.querySelectorAll("form[data-confirm]").forEach((form) => {
      form.addEventListener("submit", (event) => {
        if (!window.confirm(form.dataset.confirm)) event.preventDefault();
      });
    });

    document.querySelectorAll("[data-print]").forEach((button) => {
      button.addEventListener("click", () => window.print());
    });

    document.querySelectorAll("[data-copy]").forEach((button) => {
      button.addEventListener("click", async () => {
        const field = document.getElementById(button.dataset.copy);
        try {
          await navigator.clipboard.writeText(field.textContent.trim());
          button.textContent = "Copied";
        } catch (error) {
          const range = document.createRange();
          range.selectNodeContents(field);
          window.getSelection().removeAllRanges();
          window.getSelection().addRange(range);
          button.textContent = "Selected: press Ctrl+C or ⌘C";
        }
      });
    });

    let key = stored();
    const wrapped = document.querySelector("[data-wrapped-key]");
    const wrapKey = stored(WRAP_STORAGE);
    if (!key && wrapped && wrapKey) {
      try {
        key = await unwrapLabelKey(wrapKey, wrapped.dataset.wrappedKey);
        store(key);
      } catch (error) {
        key = null; // the password changed elsewhere: "Show names" still works
      }
    }
    if (key && !document.querySelector("form[data-set-password]")) {
      await showLabels(key);
      await showName(key);
    }

    const unlock = document.querySelector("form[data-unlock]");
    if (!unlock) return;
    if (document.querySelector("[data-label]:not(.decrypted), [data-name]:not(.decrypted)")) {
      unlock.hidden = false;
    }
    unlock.addEventListener("submit", async (event) => {
      event.preventDefault(); // the number never leaves this page
      const input = unlock.querySelector("[name=business_number]");
      const message = unlock.querySelector("[data-unlock-error]");
      let opened = false;
      let derived = null;
      try {
        derived = await labelKey(input.value);
        await showName(derived);
        const result = await showLabels(derived);
        opened = result.shown > 0 || Boolean(document.querySelector("[data-name].decrypted"));
      } catch (error) {
        // not a business number
      }
      if (opened) {
        store(derived);
        input.value = "";
        unlock.hidden = true;
        if (message) message.textContent = "";
      } else if (message) {
        message.textContent = "That number doesn't open these names.";
      }
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
