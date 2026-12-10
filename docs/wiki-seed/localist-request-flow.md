---
type: SYSTEM
title: What happens when you send Localist a message
description: The path of one message through Localist. The controller asks the Planner for a route, runs any tools through localist-mcp, gathers documents and memories, builds the prompt, calls the chat model, then may save a memory.
tags: [localist, request-flow, controller, architecture]
created: 2026-12-09
updated: 2026-12-10
---

Each message goes from the app to the backend (port 8001) and through these steps.

1. **ControllerAgent** receives the message with its conversation and any attachments.
2. **Planner** returns a routing plan: which agent answers, which tools to call, and whether to
   search your documents or memories. It uses rules only, never a model call. See
   [[localist-planner-routing]].
3. **Tools** run first, through the MCP tool dispatcher, which talks to localist-mcp (port 8003).
   If a web search fails, Localist searches your own documents instead.
4. **Retrieval** adds up to 3 documents on document routes, plus relevant memories, matching lines
   from your user profile, and related wiki pages from the concept graph.
5. **PromptBuilder** puts it all into the prompt in a fixed slot order. See
   [[localist-prompt-contract]].
6. **An agent answers.** ConversationalAgent handles almost every message. WikiAgent handles
   ingesting a document into the wiki and proposing edits to wiki pages.
7. **Answer check:** an empty or junk reply (for example "Let me search for that…" and nothing
   more) is cleared and the model is asked once more. If that also fails, you get a short
   "couldn't answer, please ask again" message.
8. **Memory:** after the reply, Localist may save one durable fact from the exchange, such as a
   preference, correction or decision. See [[localist-episodic-memory]].

The reply streams into the chat with its route label and source chips: 📄 a wiki page, 📁 a raw
file, 🌐 a web page, 📘 one of Localist's built-in docs (click it to open that page).

Related: [[localist-overview]], [[localist-tools]].
