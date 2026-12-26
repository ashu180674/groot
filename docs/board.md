# Groot's whiteboard

Some things are better seen than heard. Groot has a board of its own on your Mac: when it has
something to show, a sheet of glass comes in at the side of the screen with the picture on it,
and Groot says only the point of it.

> **You:** Where did November go?
> **Groot:** Travel made the difference.
> *(On the board: what you spent and saved, a bar chart by week, and a ring of where it went.)*

![Groot's board with cards on it](assets/groot-board.png)

## Using it

Ask for it, or don't: Groot draws by itself when a list, numbers, a plan or how things connect is
quicker to look at.

- “Put my week on the board.” “Chart that.” “Draw how that works.”
- “Add the hotel to the trip card.” “Make it a line chart.”: the card is redrawn where it is.
- “Keep my to-dos on the board.” “Clear the board.” “Bring that back.”
- “Open the board.” “Close the board.”: it opens empty too.

**⌥⇧W** shows the board or puts it away; so do Esc in it, its close button and **Board** in the
menu. **Tasks** and **Changes in the Last Day** in the menu open it at that place. It never takes
the keyboard from the app you are in. Drag it by its top edge and resize it: it opens where you
left it. Once open it stays, empty or not, while Groot thinks, draws and works on your Mac: only you
put it away, or ask Groot to. Groot's clicks go straight to the app under it. To have it wait
until you call it, turn off **Open When Groot Draws** in its **…** menu.

On each card: **pin** keeps it until you take it off, **×** takes it off (with Undo for a few
seconds), and a live card can be read again at once. A link on a card shows its whole address
before anything opens.

### Always there

Beside the cards are four places to look through yourself, without asking Groot. Settings is for
what you set; these are for what you look at, and what you can do about it is right there:

| Tab | What is in it | What you can do there |
| --- | --- | --- |
| **Today** | Your to-dos, the reminders still to come, and what Groot is working on | Tick one off, cancel one, stop one |
| **Notebook** | **About you**: what Groot has learned. Then your [workspaces](workspace.md): every document, report and list, drawn rather than read out, and a search through all of it | Add or forget a fact. Make a workspace, drop files on it, delete one for good |
| **Tools** | The [tools Groot made](made-tools.md): what each does and may reach, its script, its timers, and what it returned lately | Turn one on or off, take a website or folder away, cancel a timer, go back to the script before, delete one |
| **Activity** | **Outputs**: what every tool gave Groot in the last week, for which question, asked with what. **Changes**: what Groot changed. **Tokens**: [what it used](performance.md#token-usage), by day, activity and model | Look further back |

Ticking off, cancelling and forgetting wait a few seconds with **Undo**. Deleting for good asks
first. None of it asks a model, and Groot can do none of it by drawing a card.

Outputs come from the conversation timeline, so with `GROOT_TRACE_ENABLED=false` there are none,
secrets are taken out of them, and a long one is only as much as the timeline kept. Tokens are
counted on the machine the service runs on, and shown only there.

## What can be on a card

| | |
| --- | --- |
| **Words** | Paragraphs, headings, lists with or without boxes to tick, quotes, code, links |
| **Tables** | Up to 200 rows; numbers line up on the right |
| **Numbers** | A few big figures, each with a label and a note |
| **Charts** | Bar, line, area and pie. Point at one to read a value, or switch it to its numbers |
| **Timelines** | What happens when |
| **Flows** | Boxes and arrows, laid out by Groot's code |
| **Sketches** | Boxes, circles, lines, arrows and words at places Groot chooses |

It is data, not a web page: a card can't run anything, load a picture or reach the internet,
whoever wrote the words on it.

## Live cards

“Keep my to-dos on the board” makes a card that names a tool instead of holding text. Groot's
code asks that tool and draws what it returns: when the card is made, when you press its button,
as soon as Groot changes something on the same server (tick off a to-do and the card follows), and
while the board is open: every minute, or every five for a server you added and for a made tool,
since those may ask a service elsewhere.

- A live card can ask only a tool that **reads**, or a tool Groot made. That is checked each time
  it is read, with the same rules as when Groot calls it: mark the tool as a change, or turn the
  made tool off, and the card says so.
- What came back is held in memory and never written to disk. Only the question is kept.
- If it can't be read, the card keeps what it showed last, with the reason above it.

A [made tool](made-tools.md) can feed a card any of the drawings: it returns rows, or the text
described below. So Groot can build you a small dashboard: it writes the tool once, and the card
keeps itself up to date from then on.

## What it costs

Drawing has to be cheap, or the answer comes late.

- A card is written in short markdown-like text. A chart is a line for each row, about half of
  the same thing as JSON.
- For a live card the model writes only the tool's name and arguments, however long the result
  is. It is told what kind of thing came ("5 rows (Title, When, Location)"), never the rows.
- The four tools and their guidance add about 950 tokens to the instructions (counting four
  characters to a token), under 5% of them all, and are read from the prompt cache after the
  first question.
- Refreshing uses no model at all.

## In a terminal

```sh
groot board                  # what is on it, drawn in plain text
groot board keep <id>        # or let-go, remove, restore, refresh
groot board clear            # everything you don't keep
groot workspace show <id>    # a notebook document, or a part of one
groot workspace find words   # search everything in it
groot timeline --outputs     # what each tool returned
```

The other tabs are `groot todos`, `groot reminders`, `groot tasks`, `groot memory`, `groot tools`,
`groot history` and `groot tokens`.

On Linux and from a phone there is no board window. When no screen shows the board, Groot is told
so and also gives the answer in words.

## How it is built

```
 model ──whiteboard__show──▶ agent/loop.py ──▶ servers/whiteboard/ ──▶ board.db   (the cards)
                                 │  ▲
                        follow   ▼  │ read_live (only what reads)
                             core/board.py ◀── tools/hub.py  on_change
                                 │
                  GET /board?after=…&wait=…  ──▶ groot board --watch ──▶ the helper (Board*.swift)
```

- **`servers/whiteboard/`** keeps the cards and checks that they can be drawn. The model has
  `show`, `look`, `clear` and `window`, which opens or closes the board where it is shown. Drawing is a `private_write`: only you see it, and one call undoes
  it, so it runs without asking.
- **`domain/board/`** turns the short text (`markup.py`) or any tool's result (`data.py`) into
  typed blocks (`blocks.py`). A block that can't be drawn is refused with the line and how to
  write it, so the model puts it right in the same answer.
- **`core/board.py`** adds what live cards show, and tells clients of changes. A client asks for
  the board after the revision it has and waits; nobody polls.
- **`agent/follow.py`** is how the loop hears what came of a drawing without knowing about the
  board: anything can follow a private write, and what it read counts as read.
- **The helper** draws the blocks and holds no logic. Its other tabs are the same `groot` commands
  you have in a terminal, read again when you open one, every minute while you look at Today, and
  when Groot has finished an answer.

Reading other people's text for a card taints the conversation as if the model had read it, since
the names of its columns can be theirs. `whiteboard__look` is marked untrusted for the same
reason.

### The text of a card

Markdown, and these blocks, a row to a line with `|` between:

````
```stats
Spent | ₹84,200 | −6% on October
```
```chart bar
Week | Food | Travel
3 Nov | 4200 | 1800
```
```timeline
09:30 | Standup | Room 4
```
```flow
Ask -> Loop -> Model: reads
Loop -> Tools
```
```sketch 100x60
box green 5 5 30 20 Service
arrow blue 35 15 60 15 asks
circle 75 15 10 You
```
````

### A new kind of drawing

A model in `domain/board/blocks.py`, a way to write it in `markup.py`, how a terminal shows it in
`plain.py`, a view in `clients/macos/Sources/BoardBlocks.swift`, and a line in the docstring of
`show`. A helper that doesn't know a kind yet skips it.
