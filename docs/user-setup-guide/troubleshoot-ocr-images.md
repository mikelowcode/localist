---
type: SYSTEM
title: Image descriptions or PDF text recognition (OCR) aren't working in Localist
description: Why Localist doesn't describe an image, or can't read the text in a PDF or picture. Text recognition uses Apple Vision on your Mac; descriptions need a vision model in Ollama, set in Settings → General → Image Understanding.
asks:
  - "images aren't described"
  - "PDF text isn't read"
  - "OCR doesn't work"
  - "photo attachments do nothing"
tags: [localist, troubleshooting, images, ocr, pdf, image-understanding, vision-model]
created: 2026-12-09
updated: 2026-12-09
---

Localist reads images and PDFs in two separate steps.

## Text recognition (OCR)

Text in PDFs and images, plus QR codes and barcodes, is read on your Mac by Apple Vision. This
needs Apple Silicon, which the Localist app always runs on. (When running from source on another
kind of computer, PDFs can't be read.)

- Only the first 20 pages of a PDF are read.
- A PDF of scanned pages works; a blurry or handwritten one may come back partly empty.
- If nothing is recognised, check `mcp.log` in `~/Library/Logs/Localist/`.

## Image descriptions

A short description of a photo comes from a vision model in **Ollama**, whichever backend you chat
with. **Settings → General → Image Understanding → Describe images with** chooses:

- **Automatic — a model on this Mac** (the default): a local Ollama model that can see images. If
  Ollama isn't running, or none of your models can see images, you get Apple's analysis only, with
  no description. Download a vision-capable model in Ollama (Gemma 4 can see images) to fix it.
- **Off — Apple's analysis only:** no description, on purpose.
- **A specific model.** One under "Ollama Cloud — sends the image to Ollama" sends the image off
  your Mac. "(not found)" next to it means Ollama no longer has that model.

## Attaching

Supported images are `.png`, `.jpg`, `.jpeg`, `.webp` and `.heic`. A thumbnail in your message
means the file arrived; click it to view it.

Related: [[setup-adding-documents]], [[troubleshoot-slow-or-memory]].
