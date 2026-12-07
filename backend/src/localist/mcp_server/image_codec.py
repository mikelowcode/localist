"""
Re-encode an image with macOS ImageIO (pyobjc Quartz).

Shared by read_image's description step (ocr_ollama._prepare_image, which
shrinks an image for the vision model) and by chat attachments
(chat_attachments.py, which makes a JPEG copy of a HEIC photo so browsers
other than WebKit can show it, §11.10).

Quartz ships with the [ocr] extra (Apple Silicon only). It is imported
inside the function so this module loads everywhere; without Quartz the
call raises ImportError and each caller decides what to do instead.
"""

from __future__ import annotations


def reencode_image(data: bytes, *, max_side: int, as_png: bool, name: str) -> bytes:
    """
    Decode any image macOS can read (incl. HEIC/WEBP), apply its EXIF
    orientation, cap the longest side at max_side (never enlarging), and
    encode it as PNG (as_png) or JPEG at quality 0.85.

    Raises ImportError when Quartz isn't installed, and ValueError (naming
    `name`) when the bytes can't be decoded or re-encoded.
    """
    import Quartz
    from Foundation import NSData, NSMutableData

    source = Quartz.CGImageSourceCreateWithData(NSData.dataWithBytes_length_(data, len(data)), None)
    if source is None or Quartz.CGImageSourceGetCount(source) < 1:
        raise ValueError(f"'{name}' could not be decoded as an image")
    image = Quartz.CGImageSourceCreateThumbnailAtIndex(source, 0, {
        Quartz.kCGImageSourceCreateThumbnailFromImageAlways: True,
        Quartz.kCGImageSourceCreateThumbnailWithTransform:   True,
        Quartz.kCGImageSourceThumbnailMaxPixelSize:          max_side,
    })
    if image is None:
        raise ValueError(f"'{name}' could not be decoded as an image")

    out = NSMutableData.data()
    dest = Quartz.CGImageDestinationCreateWithData(
        out, "public.png" if as_png else "public.jpeg", 1, None
    )
    Quartz.CGImageDestinationAddImage(
        dest, image, None if as_png else {Quartz.kCGImageDestinationLossyCompressionQuality: 0.85}
    )
    if not Quartz.CGImageDestinationFinalize(dest):
        raise ValueError(f"'{name}' could not be re-encoded")
    return bytes(out)
