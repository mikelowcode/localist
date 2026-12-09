---
type: SYSTEM
title: Attaching files, images and PDFs in a Localist chat
description: What happens when you attach files in a Localist chat. Text files go straight into the prompt. PDFs and images are read on your Mac with Apple Vision, and photos also get a short description from a vision model.
tags: [localist, attachments, images, pdf, ocr, image-understanding]
created: 2026-12-09
updated: 2026-12-09
---

## What you can attach

Text and code files (`.md`, `.txt`, `.py`, `.json`, `.csv` and more), images (`.png`, `.jpg`,
`.jpeg`, `.webp`, `.heic`) and PDFs. You can also pin an existing wiki page to the chat.

## What happens to each

- **Text files** go into the prompt as session files: up to about 4,000 tokens each and 20,000 in
  total. Longer files are cut, and marked as cut.
- **PDFs:** the text is extracted on your Mac with Apple Vision. This needs Apple Silicon.
- **Images:** Apple's on-device analysis reads any text, QR codes and barcodes, recognises what's
  in the picture and counts faces. A vision model also writes a short description. By default
  that's a local Ollama vision model. Settings → General → **Image Understanding** chooses
  automatic, off (Apple's analysis only), or a specific model. Choosing a `-cloud` model sends the
  image to Ollama Cloud.

## Afterwards

The image or PDF shows in your message as a thumbnail or a small card; click it to view it. It
stays with the conversation, and it's deleted with the conversation or when Data Retention removes
the messages. To keep a file's content, click **Ingest into wiki** on the attachment.

Related: [[localist-wiki-ingestion]], [[localist-privacy-and-data]], [[localist-prompt-contract]].
