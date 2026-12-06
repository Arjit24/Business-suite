"""Labels are decrypted in the browser (static/accounts/owner.js) exactly as the app
encrypts them (core/orvel_members.py). The fixture was made by the app's own code."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from accounts import numbers
from accounts.owner import SCRIPT
from accounts.signing import b64decode, b64encode

FIXTURE = Path(__file__).parent / "fixtures" / "labels.json"
VECTORS = json.loads(FIXTURE.read_text(encoding="utf-8"))


def key_for(business_number: str) -> bytes:
    number = numbers.normalise(business_number, numbers.BUSINESS)
    return HKDF(hashes.SHA256(), 32, salt=None, info=b"orvel label v1").derive(number.encode())


def open_label(key: bytes, label: str) -> str:
    raw = b64decode(label)
    return AESGCM(key).decrypt(raw[:12], raw[12:], None).decode("utf-8")


def test_the_scheme_written_in_the_plan_opens_the_apps_labels():
    key = key_for(VECTORS["business_number"])
    for vector in VECTORS["labels"]:
        assert open_label(key, vector["label"]) == vector["text"]
    with pytest.raises(InvalidTag):
        open_label(key, VECTORS["other_business_label"])


NODE_CHECK = r"""
const labels = require(process.argv[1]);
const vectors = require(process.argv[2]);
(async () => {
  const out = { texts: [], typed_keys: [], other: null, bad_number: null };
  const key = await labels.labelKey(vectors.business_number);
  out.key = key;
  // However it's typed: lower case, spaces instead of dashes, O for 0.
  for (const typed of [vectors.business_number.toLowerCase().replace(/-/g, " "),
                       vectors.business_number.replace(/0/g, "O")]) {
    out.typed_keys.push(await labels.labelKey(typed));
  }
  for (const v of vectors.labels) out.texts.push(await labels.decrypt(key, v.label));
  try { await labels.decrypt(key, vectors.other_business_label); out.other = "opened"; }
  catch (error) { out.other = "refused"; }
  try { await labels.labelKey("M7QK-4M2X-9TRD-E61H-PZ0W"); out.bad_number = "accepted"; }
  catch (error) { out.bad_number = "refused"; }
  console.log(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js (CI runners have it)")
def test_the_browser_code_opens_the_apps_labels():
    result = subprocess.run(  # noqa: S603 - fixed arguments
        [shutil.which("node"), "-e", NODE_CHECK, str(SCRIPT), str(FIXTURE)],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    out = json.loads(result.stdout)
    assert out["texts"] == [v["text"] for v in VECTORS["labels"]]
    assert out["key"] == b64encode(key_for(VECTORS["business_number"]))
    assert out["typed_keys"] == [out["key"], out["key"]]
    assert out["other"] == "refused"
    assert out["bad_number"] == "refused"
