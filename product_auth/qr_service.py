"""QR code generation for product authenticity verification.

Each product gets a unique serial (UUID4, not sequential/guessable - a
counterfeiter shouldn't be able to enumerate valid serials by incrementing
a number). The QR encodes a verification payload (tenant + serial) that the
scanning client sends to POST /scan.

SVG output (not PNG) deliberately - it needs no Pillow/native imaging
dependency, which keeps this installable in restricted/offline
environments, consistent with the TF-IDF-over-embeddings choice in rag/.
"""
import io
import uuid
from urllib.parse import quote

from core.config import PUBLIC_VERIFICATION_BASE_URL

import qrcode
import qrcode.image.svg


def generate_serial() -> str:
    return f"PRD-{uuid.uuid4().hex[:12].upper()}"


def generate_qr_svg(serial: str, tenant_id: str) -> str:
    """Return an SVG QR code containing a browser-openable verification URL."""
    payload = (
        f"{PUBLIC_VERIFICATION_BASE_URL}/verify/"
        f"{quote(tenant_id, safe='')}/{quote(serial, safe='')}"
    )
    factory = qrcode.image.svg.SvgImage
    img = qrcode.make(payload, image_factory=factory, box_size=8, border=2)
    buffer = io.BytesIO()
    img.save(buffer)
    return buffer.getvalue().decode("utf-8")
