from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.core.management.base import BaseCommand

from accounts.signing import paserk_id, paserk_public, paserk_secret


class Command(BaseCommand):
    help = (
        "Print a new Ed25519 signing key (PASERK k4.secret). Add it to the END of "
        "ACCOUNTS_SIGNING_KEYS to rotate: the newest key signs tokens, older ones stay to "
        "check old tokens and endorse the next."
    )
    requires_system_checks: list = []

    def handle(self, *args, **options):
        key = Ed25519PrivateKey.generate()
        self.stdout.write(paserk_secret(key))
        self.stdout.write(f"# key id: {paserk_id(key.public_key())}")
        self.stdout.write(f"# public: {paserk_public(key.public_key())}")
