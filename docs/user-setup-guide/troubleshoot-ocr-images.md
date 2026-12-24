---
type: SYSTEM
title: Image descriptions or PDF text recognition (OCR) aren't working in Localist
description: Why Localist doesn't describe an image, or can't read the text in a PDF or picture. Text recognition uses Apple Vision on your Mac; descriptions need a model that can see images, in oMLX or Ollama. See Settings → General → Image Understanding.
asks:
  - "images aren't described"
  - "PDF text isn't read"
  - "OCR doesn't work"
  - "photo attachments do nothing"
tags: [localist, troubleshooting, images, ocr, pdf, image-understanding, vision-model]
created: 2026-12-09
updated: 2026-12-24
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

A short description of a photo is written when you attach it. Which model writes it depends on
your backend. **Settings → General → Image Understanding** shows the one in use.

### With oMLX

Your oMLX chat model describes images itself, and Ollama is never used for them, even if you chose
an Ollama model earlier. If you get no description:

- The chat model must be able to see images (Gemma 4 can). If it can't, the card says so and you
  get Apple's analysis only. Pick another under **Chat Model**.
- "Not enough free memory" means your Mac was short of memory at that moment. Close other apps or
  use a smaller model, then attach the image again.
- Check that **Describe images with** isn't set to **Off**.

### With Ollama or OpenRouter

**Describe images with** chooses:

- **Automatic — a model on this Mac** (the default): a local Ollama model that can see images. If
  Ollama isn't running, or none of your models can see images, you get Apple's analysis only, with
  no description. Download a vision-capable model in Ollama (Gemma 4 can see images) to fix it.
- **Off — Apple's analysis only:** no description, on purpose.
- **A specific model.** One under "Ollama Cloud — sends the image to Ollama" sends the image off
  your Mac. "(not found)" next to it means Ollama no longer has that model.

## The answer missed something in the photo

The chat model answers from the written description, not the picture, so a small detail the
description left out is missed. If it matters, look at the photo yourself.

## Attaching

Supported images are `.png`, `.jpg`, `.jpeg`, `.webp` and `.heic`. A thumbnail in your message
means the file arrived; click it to view it.

Related: [[setup-adding-documents]], [[troubleshoot-slow-or-memory]].
