# Localist

**A private AI assistant that lives on your Mac.**

Localist remembers what matters to you between conversations, looks things up on the web, reads
your own documents and pictures, and keeps you up to date with the news. Your chats, memories and
files stay on your Mac. You choose where the AI itself runs: on your Mac, or in the cloud when you
want a bigger model.

![The Localist app: a chat about local versus cloud AI, with the Live Feed on the right](docs/images/hero.png)

---

## What it does

**Remembers you.** Tell Localist your preferences, decisions or corrections and it remembers
them in later conversations. You can look through everything it has remembered, and approve
or reject what it picked up, in the **Memory** tab.

![The Memory tab, listing facts Localist has remembered](docs/images/memory.png)

**Looks things up.** Ask about something current and Localist searches the web, reads the pages,
and tells you where its answer came from. It can also read a link you paste, look up Wikipedia,
check GitHub projects, and dig deeper with `/research` when one search isn't enough.

![A reply built from a web search, with its sources listed](docs/images/web-answer.png)

**Understands your pictures and documents.** Attach a photo, screenshot or PDF and ask about
it. Localist describes what's in a picture, reads any text, QR codes or barcodes in it, and
answers questions about your documents. By default, pictures are read on your Mac.

![Localist describing an attached photo of a graffiti-covered stop sign](docs/images/image-understanding.png)

**Keeps you up to date.** The **Live Feed** panel shows today's news, the top stories on Hacker
News, and new releases from GitHub projects you follow. Click **Tell me more** on any news or
Hacker News story to discuss it in the chat.

**Gives you a daily news brief.** Ask for your **daily news brief** in the chat and Localist
gathers about 16 of the day's stories from several sources at once, in sections: your country, the
world, your state, the topics you pick, and Hacker News. Each story shows how old it is, and
repeats are left out. Buttons under every reply suggest what to ask next, such as "Tell me more
about" a story or "Summarize the comments on" a Hacker News thread.

![A daily news brief in the chat, with blue section headings and each story's age, beside the Live Feed panel; the chat box suggests a follow-up to fill with Tab](docs/images/daily-news-brief.png)

**Helps you write.** Edit any reply and save it as a file, or use **Compose Mode** to gather
pieces of several replies into one document.

![Editing a reply in place, ready to save it as a .md or .txt file, with the Compose Mode document panel open](docs/images/save-reply.png)

**Lets you choose the AI.** Run a model on your own Mac with [Ollama](https://ollama.com) or
[oMLX](https://github.com/jundot/omlx), so nothing you ask leaves your computer. Or use a cloud model (Ollama Cloud, or
[OpenRouter](https://openrouter.ai), which has free models) for faster or bigger answers. You can
switch at any time in **Settings**, without restarting.

![Settings → General: choosing the runtime backend, chat model and hybrid inference](docs/images/settings.png)

---

## Get the Mac app

**You need:** a Mac with Apple Silicon (M1 or later), and one of these to run the AI:

- [Ollama](https://ollama.com): free, runs AI models on your Mac (and can also use Ollama's cloud
  models).
- [oMLX](https://github.com/jundot/omlx): free, runs AI models on your Mac, built specifically for Apple Silicon.
- An [OpenRouter](https://openrouter.ai) account: runs in the cloud, with free models available.

1. **Download** the latest `.dmg` from the
   [Releases page](https://github.com/mikelowcode/localist/releases).
2. **Install.** Open the `.dmg` and drag **Localist** into your **Applications** folder.
3. **Allow it to open (first time only).** Localist isn't signed with an Apple developer
   certificate, so macOS blocks it the first time:
   1. Open **Localist**. macOS says it's from an unidentified developer and offers **Move to
      Trash** or **Done**. Click **Done**.
   2. Open **System Settings → Privacy & Security** and scroll down to **Security**. You'll see
      "Localist" was blocked to protect your Mac.
   3. Click **Open Anyway**, then enter your Mac password when asked.

   Localist opens, and from then on it opens normally.
4. **Open Localist** and go to **Settings → General → Runtime Backend**. Choose where the AI runs:
   - **Ollama**: install [Ollama](https://ollama.com), open it, and download a chat model (for
     example Gemma 4). Then choose **Ollama** here and pick that model under **Chat Model**.
   - **oMLX**: install [oMLX](https://github.com/jundot/omlx), start its server, and load a chat model (for example Gemma 4). Then
     choose **oMLX** here and pick that model under **Chat Model**.
   - **OpenRouter**: create an API key on [openrouter.ai](https://openrouter.ai) and paste it into
     **Settings → Advanced → API Keys**. Then choose **OpenRouter** here; a free model is selected
     for you.
5. **Optional: turn on web search.** Get a free key from LangSearch and paste it into
   **Settings → Advanced → API Keys**. Each key has a link to the page where you create one. Keys
   for news and GitHub go there too. (To search with Brave instead, add its key there too, then add
   the line `SEARCH_PROVIDER=brave` to `~/Library/Application Support/Localist/.env` and restart
   Localist.)

That's it. Start chatting.

---

## Run it from source

If you're comfortable with Terminal, you can run Localist from its source code instead of the app
and use it in your browser. This also gives you a few extras the app doesn't have yet, such as
charts. You'll need Python 3.11 or later, Node.js 20, and Ollama, oMLX or an OpenRouter key.

```bash
git clone https://github.com/mikelowcode/localist.git
cd localist/backend
python -m venv .venv && source .venv/bin/activate
pip install -e ".[ocr,chart,dev]"
cp .env.example .env
cd ../localist-ui && npm install && cd ..
./start_localist.sh
```

Then open <http://localhost:5173> in your browser and choose where the AI runs, as in step 4
above. Press Ctrl+C in Terminal to stop Localist. [CONTRIBUTING.md](CONTRIBUTING.md) has the full
setup and every setting.

---

## Your privacy

- **Your data stays on your Mac.** Conversations, memories, documents and settings are stored on
  your computer, never uploaded.
- **Only what's needed goes out.** Localist goes online only to do something you asked for, such as
  search the web, read a page or fetch the news, and sends only that search or link.
- **You decide where the AI runs.** With a model on your Mac, your questions never leave it. If you
  choose a cloud model, your conversation is sent to that service.

The details are in [PRIVACY.md](PRIVACY.md).

---

## Good to know

- **Early beta.** Localist is a public beta, so expect rough edges.
- **First setup is manual.** The app doesn't walk you through setup yet; follow step 4 above.
- **Charts only in the source version.** The Mac app can't draw charts yet.
- **Unsigned app.** That's why you have to allow it in Privacy & Security the first time.

---

## What's new

**In v0.1.9:** Localist can now understand the photos you attach, and they stay in the conversation
with your PDFs; the app is less than half its previous size; and **Tell me more** on Hacker News
stories works properly.

See the [changelog](CHANGELOG.md) for every version.

---

## Contributing

Want to help, or curious how it works? Start with [CONTRIBUTING.md](CONTRIBUTING.md).

Licensed under the [MIT License](LICENSE). Third-party licenses are listed in
[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).
