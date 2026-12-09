---
type: SYSTEM
title: Localist Design Philosophy (the five design principles)
description: The five principles behind Localist's design. Local-first sovereignty, a hybrid inference model, a platform-agnostic architecture, deterministic agency, and open standards and transparency.
tags: [localist, design-philosophy, principles, local-first, deterministic-agency]
created: 2026-07-10
updated: 2026-12-09
---

## 1. Local-first sovereignty

The user keeps full ownership and control of their data. Everything Localist keeps (memories, user
profile, document index, chat history and the wiki) stays on the user's device in SQLite (WAL
mode). No user data is stored on a remote server.

## 2. Hybrid inference model

Localist is built for flexibility, not strict air-gapping. It prefers local models (Ollama, oMLX)
but can use cloud models (Ollama Cloud, OpenRouter) when the user chooses.

- **The constraint:** cloud models are stateless LLMs inside the Localist harness.
- **The boundary:** using a cloud model for inference never extends to storage. User data,
  memories and embeddings stay local.

## 3. Platform-agnostic architecture

- **Current state:** a Mac app for Apple Silicon, with a swappable inference engine (Ollama, oMLX,
  OpenRouter) and a cross-platform base install.
- **Ambition:** Windows PC support. macOS is a deployment choice, not a fundamental constraint.

## 4. Deterministic agency

- **Deterministic routing:** the Planner makes no model calls, so the same message always takes
  the same route and no logic flow is "hallucinated".
- **Stateless execution:** the harness keeps behaviour the same with a local or a cloud model.

## 5. Open standards and transparency

- **Open code and permissive dependencies:** Localist is MIT-licensed and built on permissively
  licensed libraries. The user chooses which model runs, and open-weight models running locally
  are the default path.
- **Transparency:** every answer shows its route and its sources (your documents, the web, or the
  model's own knowledge), without simulating certainty. Every memory records its source.

Related: [[localist-overview]], [[localist-privacy-and-data]], [[localist-planner-routing]].
