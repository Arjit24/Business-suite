/* Orvel Owner pages: member labels decrypted in the browser, and small page helpers.
 *
 * The scheme matches the app's core/orvel_members.py (Phase 8 step 4):
 *   key   = HKDF-SHA256(ikm = the business number normalised: 20 characters, upper case,
 *                       no dashes or spaces, as ASCII; salt = none (32 zero bytes);
 *                       info = "orvel label v1"; 32 bytes)
 *   label = base64url-without-padding(12-byte nonce || AES-256-GCM ciphertext and tag),
 *           no associated data, UTF-8 text.
 *
 * The server only ever holds the ciphertext. The business number is never stored here:
 * only the label key derived from it, in this tab's sessionStorage, cleared on sign-out.
 * Loads in browsers (window.OrvelLabels) and in Node (require) for the tests.
 */
(function () {
  "use strict";

  const subtle = globalThis.crypto.subtle;
  const STORAGE = "orvel-label-key";
  const INFO = new TextEncoder().encode("orvel label v1");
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

  const api = { normalise, labelKey, decrypt, b64urlEncode, b64urlDecode };

  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else globalThis.OrvelLabels = api;

  if (typeof document === "undefined") return;

  function stored() {
    try {
      return sessionStorage.getItem(STORAGE);
    } catch (error) {
      return null;
    }
  }

  function store(key) {
    try {
      if (key) sessionStorage.setItem(STORAGE, key);
      else sessionStorage.removeItem(STORAGE);
    } catch (error) {
      // No storage (private window, blocked): names show only until the page changes.
    }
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
    document.querySelectorAll("form[data-sign-in]").forEach((form) => {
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

    if (document.querySelector("[data-forget-key]")) store(null); // the account was closed

    document.querySelectorAll("form[data-sign-out]").forEach((form) => {
      form.addEventListener("submit", () => store(null));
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

    const key = stored();
    if (key) await showLabels(key);

    const unlock = document.querySelector("form[data-unlock]");
    if (!unlock) return;
    if (document.querySelector("[data-label]:not(.decrypted)")) unlock.hidden = false;
    unlock.addEventListener("submit", async (event) => {
      event.preventDefault(); // the number never leaves this page
      const input = unlock.querySelector("[name=business_number]");
      const message = unlock.querySelector("[data-unlock-error]");
      let result = { shown: 0 };
      let derived = null;
      try {
        derived = await labelKey(input.value);
        result = await showLabels(derived);
      } catch (error) {
        // not a business number
      }
      if (result.shown > 0) {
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
