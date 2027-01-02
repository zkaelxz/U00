# User guide: reader and library

Part of the [user guide](user-guide.md).

## Reader & Library

### Library List view

In List view the Type, Language, Released, Status and Tags columns never break a word; a long title wraps
between words instead. Picked rows are highlighted (there is no check box column), and a picked card is
highlighted the same way. The bar that appears when titles are picked groups its controls and hints at what
each does.

### Interactive Reader

Raw and translated text side by side, for proofing and language learning.
- **Word segmentation**: jieba (Chinese), sudachipy (Japanese), kiwipiepy (Korean). Install what you need:
  `pip install jieba pypinyin` / `pip install sudachipy sudachidict_core pykakasi` / `pip install kiwipiepy`.
- **Ruby annotations**: pinyin over Chinese, furigana over Japanese kanji (Korean is skipped).
- **Click-to-define**: Chinese uses a local CC-CEDICT lookup (downloaded once, then offline). Japanese, Korean
  and unknown Chinese words use an LLM definition and need an API key.
- **Chapters**: when the title has saved chapters, a chapter button beside the page controls opens the list
  with a search box and how far each chapter is translated (and reviewed, once you have reviewed lines in it);
  each shows its translated title beside the original, and a text with volume headings (such as 第二卷 or Volume 2)
  groups the chapters under them; tapping one opens the page that holds its first line. On a novel each
  chapter starts a new page, so a chapter never opens under the end of the one before; a chapter longer than
  Lines per page goes on over more pages, each ending at the end of a paragraph when the novel's text shows
  where paragraphs end. Resuming opens the page that holds the last line you read.
- **Both / English / Original**: a three-way choice in the reading bar (in the reading settings on a phone, under
  the switches) shows each line's original beside its English (Both, the default), the English alone at full
  size, or the original alone. It is kept in this browser, and changing it does not reload the page or lose your place.
- **Pagination** keeps big chapters light. Follow-along playback highlights the spoken line using the Reader's
  own embedded clip. Reading progress saves when you change pages; playback position is stored separately.
- **Watch page** (a video title's **Watch** or an audio title's **Listen** on the Library): the title's own
  video or sound with the player on top, the line being spoken shown large under it, and every line listed
  beside it (under it on a narrower screen); the list follows the sound inside its own scroll area with the
  coming lines in view, waits a few seconds while you scroll it yourself, and clicking a line plays from
  there. While no one is speaking and the next line is at least four seconds away (an intro, music, a long
  pause), **Skip quiet** appears under the player and plays on from just before that line. On a video, the translator's note for the line being spoken (idioms, wordplay, cultural items) shows at the top of the picture when the title has one and you may use Review. A **Translator's notes** card under the line lets you hide that overlay (remembered in this browser) and, if you may edit lines, add, change or delete the current line's notes; each note needs its term (the word it is about), and a line keeps one note per term. When the lines have
  speakers, each line shows its speaker's name in that speaker's own colour with a bar of it beside the line
  (the first six speakers get different colours, a seventh repeats the first). **Listen** replays the line. The player has **Mute** and a volume slider (a phone uses its own volume keys), and
  the arrow keys on the seek bar move one second. If
  you may edit lines, **Fix Line**, a click on the English or the E key pauses the sound and opens that line's
  English to fix; **Save and play** (Ctrl+Enter) saves it and plays on from the start of the line, and Esc
  cancels from anywhere in the fix. Leaving the page with a fix typed saves it (closing the tab asks first);
  if that save fails, the fix is back in the box the next time you open the page in that tab (it is kept in
  this tab only, also when a phone puts the tab away). If someone changed the line meanwhile, the save is
  refused, the new text is shown under **It now says** and your fix stays in the box to check and save again;
  leaving the page then does not save it, and it comes back the same way, with what the line says by then.
  The keys E, L, G, X and M work while you are in the player, the line card or the list (click or Tab into one, or step with Up and Down, first).
  Space or Alt+Space plays or pauses (Alt+Space also while you fix a line), L turns Loop line on or off (while
  it is on, the line being spoken repeats until you turn it off; on this page it starts off each time you open
  it), and Up and Down move to the previous and next line. Under the line being spoken, three small buttons
  with no words, a check mark (G, "Looks right"), a cross (X, "Wrong") and a wave (M, "Mixed"), check the line
  or mark it as your own verdict, each pressed again to undo it (they are the same marks as in Review, and the
  Marked view there lists them; hold the pointer over one for its name); **Prev. Flag** (P) and **Next Flag**
  (N) jump to the nearest line you marked or a check flagged. **Study** under the original text opens that
  line's words, each with its reading (pinyin for Chinese, hiragana for Japanese) and its meaning where one is
  known: Chinese from the CC-CEDICT file once the Reader has downloaded it, and any word you already looked up
  in the Reader; it makes no paid call. A line in English, or one whose title lacks the word splitter, says
  so. The **Pinyin** (Chinese) or **Furigana** (Japanese) switch beside the original text puts the reading
  over each word, and on a line Whisper transcribed, the words light up as they are spoken (a line edited
  since shows the readings without that); the switch is remembered in this browser. The three marks need
  permission to edit lines, and a line with no English cannot be marked. On a line marked wrong, **Suggest
  better wording** opens a small box, and the card stays on that line while it is open; sending it keeps your wording as a suggestion for the learned style (the
  same lines Review's edits teach it from) and leaves the line's English as it is. Your place is kept in this
  browser and for your account: opening the page again on any device goes back where you stopped most
  recently, paused, with **Start from the beginning** (over the top of a video, as a small pill). A tab left
  paused on an older place doesn't put that place back when you close it. If you may
  edit lines and the title has lines the Review risk view lists (flagged, marked, unsure or missing a
  speaker), a **7 lines to check** bar under the player steps through them in place: **Go to the next one**
  and **‹** (previous) move there without leaving the page, and while such a line is spoken its card says
  **Check 2 of 7** with the reason, **Fix the English** and **It's fine** (which marks it as looking right, so
  the count goes down). **More** has Follow along, Read the lines and Save subtitles (on a phone it sits
  beside **‹ Library** and **Edit**, which opens the title's page as **Work on this title** does on a
  computer). For a title in a series, once you are three quarters through, a **Next** card names the title
  that follows (by episode number, else the one added after it): on a free translation engine Baihe puts its
  Transcribe, Translate and Export on the Queue by itself if you may start jobs, a paid engine waits for **Get
  it ready**, and the card offers **Watch next** as soon as it is translated (an episode that is not ready yet
  appears when this one ends). On a video title, opened at the public address (not on the PC itself), a
  **Watch elsewhere** card offers **Save to phone** (the English-subtitled copy as one file, to play with no
  signal in any player; it works in a phone's browser, and the Android app hands it to the phone's download
  manager and it lands in Downloads) and **Cast to TV**, which sends the same copy to a Chromecast or smart TV
  through the browser's cast picker; it needs a copy with the subtitles burned in, which **Make the subtitled
  copy** starts (the same as Export's **Burned-in video** under All tools; a file from Export video isn't used,
  and the copy must be an .mp4), and the TV
  plays it from a link that works for 6 hours and ends when the app restarts. A sound-only title has a **Save
  to phone** card with **Save the sound** and **Save English subtitles** (an .srt), the two files to use with
  no signal. A sound-only title's line is shown in that large card only, without the player's caption strip or
  Subtitles choice; Pop out keeps them. A **Sleep timer** card (15, 30, 45 or 60 min, **Turn off** to stop it)
  pauses the sound or video when the time is up. On a video, a swipe right on the picture with one finger
  jumps 10 seconds forward and a swipe left 10 seconds back (a **+10 s** note shows; swipes starting at the
  screen's edge are left to the phone). A title with no sound or video on this PC shows its lines with links
  to Follow along and the Reader; if the app could not find out, **Retry** asks again.
- **Share a link** (Watch page, below Cast to TV; needs the Media streaming right and the page opened at the
  public address, not on the PC itself): once the English-subtitled copy is ready, pick 1, 3 or 7 days and
  press **Make a share link**, then **Copy**. Anyone with the link can play that one episode, nothing else,
  until it runs out, you press **End shared links**, or Baihe restarts. Ten at a time per person; losing the
  right or making the title private ends them too. A copy someone already downloaded can't be taken back, and
  while they watch it counts toward your own three open streams.
- **Follow along** (in the **More** menu of a title's All tools header, not for comics): a phone-friendly screen that
  shows the title's lines on their own clock, for reading the translation while you listen to the audio in
  another app. Start and Pause run the clock, the −5 / −0.5 / +0.5 / +5 s buttons line it up with the audio,
  tapping a line jumps to it, and a switch shows English or the original. It plays no audio itself and keeps
  the screen awake while it runs.
- **Listen** (narrated novels only): the Listen section makes the narration of the whole title and shows its
  progress; while it runs, the part made so far is put together at each chapter end (on a title without
  chapters, every so often) and the player in Watch / listen plays it, carrying on from where you were each
  time more is added, and a Cancel (or a run that fails) keeps that part to play (only while the title has no
  narration yet: Make the narration again keeps playing the old one until the new one is complete); when it
  finishes, the player plays the whole title, with the lines listed beneath it in the language the voice
  speaks; the line being spoken is highlighted and clicking a line jumps the audio to it, and **Show**
  switches the list between Original and English whichever language is being spoken. Once a title has a
  narration, "Make the narration again" (folded above the player) offers the same voice engine and Voice
  language choices and replaces the track. It needs OmniVoice, Qwen3-TTS or Chatterbox installed (each has its
  own card in Diagnostics) and uses the GPU. Listen starts on an engine that is installed. **Voice language**
  picks Translation (the voice speaks the English lines) or Original language (it speaks the novel's own text,
  for example Chinese, while the English lines stay for you to read); changing it makes the next run
  regenerate the clips. Qwen3-TTS and Chatterbox need a reference clip or a voice description for every
  speaker, so Listen names the speakers that have none and does not start (OmniVoice picks voices for them
  itself, and saves each pick as that character's voice description, and on its series character, so the voice
  stays the same when later chapters bring new speakers). The voice speaks two lines of the same voice at once
  where it can (OmniVoice and Qwen3-TTS), which makes a long book faster. A chapter title written twice in a
  row is read once. Narration plays at 0.9 of the voice's own speed, for a calmer reading, with the same short
  gap between lines; **Narration pace** in Settings > Advanced > Offline, paths and limits changes that (1 is
  the voice's own speed) without changing the voice's pitch, and needs no new clips. A voice description must
  use the words OmniVoice knows (male or female, an age, a pitch, whisper, an accent); Listen names a speaker
  whose description has other words and does not start, because OmniVoice would leave every one of their lines
  silent. The narration is levelled when it is put together, so every line sits at about the same loudness
  whichever voice speaks it; a very quiet line is lifted only as far as its background noise allows, and the
  saved clips are not changed. A line the voice could not speak is left silent, and after the run Listen says
  how many were and lists the first of them by number. If more than half the lines fail, the previous track is
  kept and Listen says so, for example "Narration failed on 312 of 400 lines, so the previous track was kept."
  (or "so only the part made before that can be played" once a part had replaced it; a part that is mostly
  silent never replaces a track). If the old narration is playing when a new one finishes
  (Windows keeps the file in use), the job says so: the new narration waits and is swapped in once the old file is
  free, so stop playback and open the Reader again. If it could not be saved at all, the job says to stop playback
  and choose **Make again** (the clips already spoken are reused). Both are written to the app log; attach it when
  reporting a narration that didn't update. Without the optional pydub package Listen says "Install the pydub package in
  Diagnostics > Packages" instead of failing partway. Each line's clip is kept in the title's folder so the
  next run reuses it; after a run that made a track, clips no line uses any more (left by a changed voice,
  text or Voice language) are deleted.
- **Watch bookmarks**: with none saved, a **Bookmark this moment** button sits under the line being spoken; the
  Bookmarks card at the bottom of the Watch page appears with the first one. **Bookmark this moment** saves
  where the sound is now; each bookmark plays from its moment when tapped, can be given or change a note (up to 300
  characters) with **Note**, and is removed with **Delete** (an **Undo** next to the status line puts it back,
  with its note, for about 8 seconds). A title keeps up to 200 per account, and each account sees only its own
  (the PC has its own too, which the PC's Guest profile shares). Saving needs permission to edit lines.
- **Ear marks** (Watch page, stereo titles such as binaural ASMR dramas): a line heard mostly in one ear (at
  least 6 dB louder on that side) gets a small ◀ or ▶ in the line list and on the line being spoken. Baihe
  works them out from the title's own file the first time someone who can edit the title and start jobs opens
  the page (a short job that never holds up an edit; a mono file, or stereo whose two sides are the same, gets
  none), and again after the file or the lines' timing changes. Once at least one line has a mark, Export's
  ASS style offers **Place one-ear lines left or right**, which moves those lines to the left or right of
  their row (bottom, or top for a top-placed style); a line from an imported ASS file that places itself keeps
  its place.
- **Watch together** (a card at the bottom of the Watch page): **Start a watch party** makes a link; open it
  on another phone signed in as the same account and the title plays in step on both, so play, pause and
  moving the seek bar on one are done on the other. **Share link** sends or copies the link; **Leave** stops
  following it on this phone and **End for everyone** closes the party. Only your own account's phones can
  join (someone else's link says the party has ended), a party lives in memory so it ends when the app
  restarts or after six idle hours, and you can have three at once. A phone that will not start by itself
  shows "Press play to join in".
- **Change voice** (Listen, beside each speaker's voice): opens the title's Review screen on Change many lines >
  Voices, scrolled to the speaker cards. Voices is also shown in Guided view.
- **Test voice** (Listen, beside each speaker's voice): speaks that speaker's first line, cut to about a
  sentence, in the voice the full narration would give them, and plays it, so a voice can be judged before the
  whole title is made. It uses the engine and Voice language picked above and needs the same engine to be
  installed; a speaker an engine has no voice for gets the same "no voice yet" message instead.
- **Edit** (the pencil by the pager): shows each saved line on its own with a pencil. Click one, fix the
  English in the box that opens (Esc cancels), and Save; if the line changed meanwhile, the save is refused
  and the page shows the new text while the box keeps yours: press that line's pencil again to save it over
  the new text. Turn the pencil off to read the joined paragraphs
  again. In Edit, the glossary's names (blue) and terms (orange) are highlighted in the English and the
  original; tap one to change its translation, category and notes, or Delete it (**Delete term…**, then a
  second press to confirm). Select any English text to **Preview** and then **Replace** it in every line
  (lines edited since the preview are skipped), or **Add as term** to put it in the glossary.
- **My notes**: your own notes on the title, which other accounts don't see. Until you save one, the Reader shows
  only an **Add a note for this title** link under Save to phone; it opens the My notes fold, which stays once
  a note is saved.
- **Save to phone**: under the Reader's notes, **Save the e-book** downloads the English text as one .epub to
  read with no signal (the Android app hands it to the phone's download manager). A comic chapter's Export CBZ
  / PDF / ZIP in Scanlate then Download does the same for pages.
- **Live while translating**: while a translation runs on the title, the Reader checks about every 10 seconds
  and reloads the page you are on when new English has arrived, keeping your place on the page. A small note
  above the text says "Translating, chapter N" and goes when the run ends. It waits while you have text
  selected or a line open for editing, and only a page of a title with saved chapters refreshes. The text
  arrives a batch at a time, not word by word.
- **Settings**: text size, line spacing, width, font, lines per page, a Pronunciation above words switch (the
  pinyin, furigana or romanization over each word; words stay clickable with it off) and a Reader theme (Match
  app, Light, Sepia, Dark), separate from the app theme in the You menu. On a phone the translation sits under
  its source line instead of beside it.
  **Settings > Reading** sets the same novel choices and the comic reader's tap zones, background, page number and keep-screen-on
  as this browser's defaults.
- **Spoiler-free** (a toggle in the Reader's preferences, on by default) limits character lookups,
  explanations, relationship maps and the wiki to the lines up to the page you have reached. Ask about the
  story can still use later lines.
- **Universe wiki**: an encyclopedia built as you read (characters, places, sects, artifacts, events), updated
  on re-extraction and exportable as Markdown.
- **Story tools**: who is this character, relationship map (Mermaid), spoiler-safe recap, explain an idiom or
  reference; **Ask about the story** can use lines after the page you are on, so it can spoil (an
  answer the engine blocked or left empty shows as an error). It reads the first 300 lines of a title, and
  the relationship map the first 400 in reach; a line under the answer says so when the title is longer. These need an API key.
- **Engine chosen for members**: a member account (and anyone on another device, until an admin there presses
  **Show options**) sees "The AI engine is chosen for you." instead of the AI engine picker in Words and Story
  tools, "The voice engine is chosen for you." in Listen, and on a comic's Translate panel "The engine and
  text detector are chosen for you." instead of the AI engine and Text detector. No engine is sent: the AI
  tools and comic runs use the default engine, or Ollama when that default is one the account may not use;
  Listen uses the default voice engine, and comics use the Auto detector. A comic's automatic read-ahead on
  that Ollama counts as paid work, so it needs a monthly Spending cap like a paid engine.
- **Line tools** (in Review): "Why this?", "Re-write" (feeds the adaptive style profile) and "Re-transcribe
  this line" (re-runs Whisper on that line's audio only).
- **Re-translate selected lines** (in Review, under History): tick lines, pick an engine and model, and press
  "Re-translate selected" to redo just those lines with the title's glossary, style, characters and context
  settings. Each chosen line is shown the few lines just before and after it (as translated now), even when
  the chosen lines are far apart, so a request costs a little more input but makes no extra calls. It replaces
  their English, hand edits and Checked lines included; the estimate shows before you start. The engine, model
  and settings you pick here apply to these lines only: the title's later runs, the Queue and Library batches keep the title's
  own (Run 3 times and retrying failed lines work the same way). **Redo lines N to M** boxes tick a whole
  stretch for you. When the run ends, a before/after list shows each changed line with **Put back**.
- **Names waiting for you** (Glossary > Names): after each whole-title translation the app looks for names the
  glossary doesn't have yet and lists them here. Type the English and press **Add** (other spellings of the
  same name become aliases), or **Ignore** so it doesn't return for that title (an **Undo** shows for 8
  seconds after Ignore). Nothing is added by itself. In Review, **Ask again** in a line's Improve panel with
  another engine keeps the earlier answer beneath, so two engines can be read side by side, and lines the
  transcriber was unsure of have a light amber tint (stronger when less sure).
- **Run 3 times, review differences** (in Review, under History; optional): translates the ticked lines (every
  line if none is ticked) three times with the title's settings, after you confirm the estimate for all three
  runs, then lists only the lines where the runs differ. On Ollama it warns that the three runs will almost
  always agree, because Ollama gives the same answer each time. Pick a version per line with a tap or the keys
  1, 2, 3 (J and K move, Z undoes the last pick), or press "Keep run N for the rest". Lines all three agree on
  keep the last run's English. The runs follow each other from the open page: if the page was closed or a run
  failed, the tool shows how many runs were recorded and **Run the remaining** finishes them. It replaces
  their English, hand edits and Checked lines included; "Restore earlier English" restores only the English of
  those lines (a line you edited since is left alone). A pick on a line whose source text changed after that run is skipped.
- **Vocabulary export**: looked-up words export as Anki-importable CSV or a `.apkg` deck (the `.apkg` needs
  `genanki`; card text shows exactly as looked up, never as HTML). Importing a title's `.apkg` again adds to
  the same deck and note type in Anki instead of creating new ones.

### Library

- **Baihe unreachable**: the Library says so once, with Retry, and reloads itself within a few seconds of
  Baihe answering again; a page you have not opened yet in that tab shows the same "Could not reach Baihe"
  text and reloads when Baihe is back, instead of the browser's error page. If that page still does not load
  while Baihe is answering, it reloads once, then stops and shows the error with **Copy error** and
  **Reload**. On a wide window a small green dot on the **You** button at the top right means Baihe answers;
  it is checked again every 30 seconds and whenever you come back to the window, so the top bar shows the
  "Can't reach Baihe" badge when Baihe stops and the dot again once it answers (a phone shows only the
  badge).
- **+ Add** at the top right of the Library (for anyone who can add titles; on a phone, **Add** in the
  bottom bar) opens the Add page, which has the link box, **Choose a file**, **Add a title by hand** and **Open
  Text**. In its Add box, paste a link or choose a file, then
  **Make English subtitles** (the run shows on the Add page), **Add only** (the New title sheet opens with the
  link already in its Link field) or, before anything is given, **Add a title by hand**. Long titles on the
  Continue shelf, the cards, the title page header and the side menu wrap onto a second line instead of being
  cut off with "…".
- **Your October** (named after last month) at the top of the Library in the first seven days of a month: what
  your account did last month (titles read and finished, comic chapters read, moments saved, days with Baihe,
  and the title you opened on the most days). It counts only titles you can still see, and reading pages, not
  listening or watching time. Days are UTC days, so reading near midnight can land in the next or previous day
  or month; clearing your reading history lets a title count as finished again. Whoever can open Settings >
  Spend history at the PC also sees the PC's spend that month. Hidden when the month has nothing to show; the
  × hides it for that month on that browser.
- **Continue shelf** with cover art and progress. Tapping a tile's cover or title opens the title; its button
  says what it does next and opens that place: **Read from page 12** (or **Continue reading**) for a title you
  are reading; for a title you are working on, **Translate 5 lines** (the Translate step), **Check the 3
  lines** (Review, with the count of lines that need a look, worded as on the title page: **Check the line**
  for one, **Check the lines** while that count is not known), **Export** once nothing needs a look, and
  **Watch**, **Listen** (both open the Watch page) or **Read** once it is exported. A tile says **Open** and
  opens the title for a comic, for a title with no lines yet, when the title list has not loaded since you
  opened the page, and when the page reloaded its data while a search or filter was hiding the title;
  otherwise a title keeps its label while a search or filter hides it. The search box finds a title by either
  title, its summary, author, studio, voice actors (also their romanized names), tags or series name; on a
  phone or in a narrow window its hint is shortened to fit, but it searches the same. With **Lines** picked
  beside the search box, Enter searches every title's lines: the newest titles come first, at
  most 50 are listed ("First 50 matches" when there are more), and a hit opens Review searched for the same
  words. When a tile is too narrow for its button, and always on a phone, the button sits on its own row under
  the title. A title on that shelf shows **Continue** instead of **Watch**, **Listen** or **Read** on its
  Library card; reading history (clearable); the shelf's heading and tiles line up with even padding.
- **Quick row** just above the list: **All titles** and **Favorite**, and **New chapters** while some titles
  have chapters you have not seen. The series list is the **Series** tab above the heading, there once you have a series. On Hold and Plan to Translate
  are no longer shown. The **Continue** shelf shows up to four titles on a computer and two on a phone.
- **Filters** (the menu beside the search box) holds **Language**, **Status**, **Reading state** (Not started, In progress, Finished, from your own reading progress), **Author** and **Type**; the
  number on it counts the ones in use, and **Clear filters** resets them. Each box has its name above it. On a phone the title list shows 20
  cards at a time with **Show more** (a computer shows 50).
- **Coming back**: Back and Forward return a page to where you had scrolled. The Library also keeps its filters
  (**Filters**, **Favorite** and the other chips) on this browser, and says **2 filters on · Clear** under the
  chips while any are on. The typed search and the **Show more** count stay until you close the tab.
- **Search** has its own box on the Library, Browse, Add, History, Jobs and Settings ("/" goes to it). The search
  button at the top, or **Ctrl+K**, searches everything from any page.
- **View** (the button beside **Filters**, a menu on a computer and a sheet on a phone) holds the list's
  **Layout** (Cards, Covers or List; a phone has Cards and Covers), **Show covers**, **Sort by** and **Group by**
  (None, Series, Media type or Status; each series group's header has **Rename** and **Delete**). All four are
  remembered in this browser. When the sorting or grouping is not the usual one, a line beside the number of
  titles says so: **Sorted: Title (A-Z) · Grouped: Series**. **Covers** shows a shelf of big covers, two across
  on a phone, with the title, type and a progress bar under each, plus Read and Details buttons. **Show covers**
  turns the cover pictures off in Cards and Covers.
- **Hide test titles**: a series' Settings tab has **Keep out of the main Library**. Its titles then leave All
  titles, the counts, Continue and recent, and the series shows **Hidden from Library**. Search still finds them,
  and a **Hidden (n)** chip beside the quick filters (shown only when something is hidden) lists them. Switching it
  off puts them back. Jobs, files and who can open the titles don't change.
- **Sort by** (under **View**; a series page has **Sort titles by**) offers Date added newest first (the default)
  or oldest first, Stream / release date oldest or newest first, and Title A-Z.
- **Cards** show a line-progress bar ("12 left" or "40 translated") and a Translate or Review button for the
  title's next step, beside Open. The quiet button beside Details says **Watch** on a video title, **Listen**
  on an audio title and **Read** on the rest (novels, narrated novels, comics and subtitle-only titles); List
  view's row and the Details sheet say the same. Watch and Listen open the Watch page; Read and Continue open
  the Reader.
- **Title names** use the app's text font, a little bolder. Chinese text in Traditional characters (names,
  Review and Watch lines) is shown in Taiwan fonts, with ， and 。 centred; Simplified text keeps mainland
  fonts. The script is read from the characters themselves, so it needs no setting.
- **Edit details and cover tools from your phone**: members and admins can change a title's details and use Make cover from video and Refresh cover from site from any device, on titles they can edit. Uploading a cover picture still follows the uploads-from-away setting.
- **Chapters and status from the site**: a Manga or novel title with a source link has **Refresh chapters and status from site** in Edit details. Opening an unfinished title does the same at most once a day; a completed one is not re-read. Sites without a reader (or that show neither value) leave the fields as they are, and a chapter count never goes down.
- **Manga and links**: saving a new source link on a title with no cover fetches the site's series picture straight away. A Manga or novel title no longer shows video or audio options (Make cover from video, Fill in details from the audio).
- **Site watermark removal**: when a Korean or Chinese chapter is saved (Sources save, tracked series, Grab, Quick grab, the browser extension), Baihe learns a repeating translucent stamp from the chapter's own pages and restores the art under it. A chapter is cleaned only when a stamp is proven, and only pixels inside the stamp change; otherwise the pages stay as downloaded. Japanese pages are never touched. Sources > Details > **Remove site watermark** turns it off per site (the phone and the extension have no per-site switch). Limits: only the first few pages of a Grab or Quick grab run stay uncleaned until the stamp is learned (about 20), a very faint stamp is not detected, short pages can keep a faint ghost of the logo, and cleaned pages are saved as PNG, so files are larger.
- **Delete a novel chapter** (on the PC only): open a chapter under **Saved chapters** and press **Delete chapter**. It names the chapter and asks first, then removes its text and its lines with their translations and notes; every other chapter and line stays as it was, and readers keep their place. It is refused while a job runs, for lines with their own times, and when the chapters and lines don't line up (nothing is guessed). A copy of the saved text, the chapter list and the deleted lines goes to the library's backups/deleted-chapters folder, which is never cleared for you, and the lines are also saved in the line history ("before deleting a chapter"). The translation text is updated only while it is a copy of the saved chapters. The source import record stays, so an update check does not bring the chapter back.
- **Reorder or delete comic chapters** (on the PC only): a comic title's Details has **Reorder or delete chapters**, with **Move earlier** and **Move later** for each chapter and **Sort by chapter number** when every chapter name holds a number. **Delete** asks first, naming the chapter and its pages, then removes the chapter's pages, text regions, finished English pictures and read marks; a copy of the database and the page pictures go to the library's backups/deleted-chapters folder, which is never cleared for you. It is refused while a job runs on the title. The source import records stay, so an update check does not bring the chapter back, but importing its link by hand adds it again.
- **Covers**: a title's cover can be uploaded by hand (Credits and cover in Edit details) or made from the
  video: **Make cover from video** takes one frame, and a title with no cover gets one by itself when a video
  is added to it (from a link, the stream's own thumbnail; otherwise a frame). Titles pulled from a source
  (Add, Online, the extension) get the picture the site shows for the series, else a frame of the
  video or page one of a comic. Once after an update, every older title with no cover gets one from its own
  video or comic page; admins can run that again (`POST /api/dramas/covers/backfill`). A cover you set
  yourself is never replaced. A comic added from a link gets the picture that page names for the series
  (its `og:image`), else page one. Older comics keep page one until you press **Refresh cover from site** in
  Credits and cover (one request through the source's own paced client; a picture that isn't cover-shaped is
  ignored). The same button on a video with a saved link takes the platform's own thumbnail (YouTube, Twitch
  and the like), wide or not, replacing the current cover. Admins can do 30 comics per press with `POST /api/dramas/covers/from-site`; nothing calls a site by
  itself after an update, and the log says how many were fetched, kept or unreachable per source. **Pick a page and crop** (comics) and **Pick a frame and crop** (videos) in Credits and cover let you
  choose the picture and drag a cover-shaped box over it. The folder list at **Library > Series** shows the cover of each series' first
  title that has one.
- **Metadata**: cover, genre, publication status, chapter count, custom tags, private notes, reading/listening
  time estimates. **Save details** and **Save credits** never replace newer text you haven't seen: if a field you
  edited (the source language aside) was changed after you started (in another tab, by someone else or by a run),
  nothing is saved, your text stays in the form and what the field says now shows under the button. Save again to
  keep yours, or press **Use this instead**.
- **Stream / release date**: set it in a title's Media > Details (empty = unknown; Baihe never guesses it from
  the date added). The Library can sort by it (titles without a date last) and **Group by** series, media type
  or status, both under **View**, with each series' titles oldest first so you can watch in order; a series page has its own **Sort
  titles by**, and both remember your choice in this browser.
- **Voice actor**: the filter lists titles credited with exactly the picked name ("Li" no longer also
  lists "Lin Yu"). Removing a title's audio or video that another program holds open, or that Baihe's account
  may not delete, says so and keeps that file on the title.
- **Dashboard**: totals, translated lines, API calls, estimated spend, cache-hit rate, per-drama costs.
- **Series**: dramas sharing a glossary or characters get a consolidated view. Each series has its own page
  (`#/series/<id>`), opened from **Series** on the Library page or from "Open series page" in a title's
  Glossary. It has three tabs: **Titles** (every title in the series with its media type and line count; each
  opens the title), **Glossary tools** (the term count, a link to the glossary and
  series instructions, and **Shared glossary** (create a named glossary, for example one per creator, or join
  an existing one; every series that joined it inherits its terms, such as slang, catchphrases and ASR
  mishearings, in translation prompts, the glossary check, name fixes after transcription and the
  transcription vocabulary hint. The series' own term wins over a shared term with the same original text,
  each term is labelled **This series** or **Shared: name**, removing a shared term (**Remove…**) takes a
  second press to confirm, and leaving the shared glossary keeps the series' own terms; the person who made a
  shared glossary, or any admin (away from the PC too), can delete it from the Shared glossary list, which
  unlinks the series that joined it and keeps their own terms; deactivating a member unlinks the shared
  glossaries they made from every series, and the glossaries stay for an admin to delete. Remaining places
  read only the series' own glossary: Retranslate for glossary terms, term spelling and sound-alike
  suggestions and user backups, which leave shared glossaries behind; the title's **Download CSV** does
  include the shared glossary's terms, so importing that file on another PC adds them all as the series' own
  terms) and **Copy terms from another series**: pick a series, see a preview such as "2 new terms will be
  added, 1 is already there and is skipped", then copy. A term the series already has, with the same original
  text ignoring case and width, is skipped and keeps its own translation and notes; the source's word
  replacements come along too (one whose word the series already replaces, ignoring case, is left as it is, up
  to 500 in all); nothing is removed from the other series, another person's private series is never offered,
  and a series with more than 2,000 terms can't be copied in one go; **Export TMX** (for people who can read
  lines) downloads the series' translation memory as a TMX file,
  and **Import TMX** (for people who can edit lines) adds the pairs of a TMX
  file, keeping the stored translation of any source the series already has, then saying "Added 3, kept 1"
  with the real counts; **Name consistency across episodes** (for people who can edit the series) is a
  read-only check: **Check consistency** lists, for each glossary term and its aliases, every English
  rendering found in the series' translated lines with line counts per title and a few examples, flags the
  renderings that are not the glossary's English (for example "Yasoch" where the glossary says "Yaso"), and
  shows plain numbers you can compare before and after a fix: names with more than one rendering, off-glossary
  lines and lines still flagged for a missing glossary name. Nothing changes until you press **Redo … lines…**
  on a flag and confirm: that sends those lines (without the ones marked Checked), title by title, to the
  stronger engine picked in Settings, so it costs like any run) and **Settings** (the series defaults first, below, then **Rename series**, refused when another series you can see has the
  same name ignoring case; **Delete series…**, PC only, first lists what goes and what stays: the titles are
  kept and become "No series", while the series glossary, word replacements, series characters, instructions,
  translation memory, dismissed suggestions and learned style profile are deleted with it. A series holding
  anything needs DELETE typed; an empty one a second press. It is refused while a job runs for any of its
  titles, and no files are touched). A title with no series gets a series of its own, shared or private as the title is, the first time you save a glossary term or
  series instructions, so a single novel can have a glossary; pick a series, or "New series…", in its Glossary
  to share one between titles. A title you take out of its own series goes back to it with the next term you
  save, unless the title was made private, shared or given to someone else since: then it gets a new one with
  its terms copied, so saving a term never changes who can see a title. The Series page's **Settings** tab starts with the series defaults (an old `?tab=defaults` link opens it): **Default title settings**, a closed fold that says how many are set, holds default title settings (translation
  engine, the Translate toggles and the Transcribe tuning; never API keys, Groq transcription or Thinking,
  which only someone allowed to use paid engines may switch on for a title): a new title in the series starts
  with them, a title moved into it gets them only for settings it has no value for, and **Apply to all titles
  in this series**, shown once at least one default is saved, previews, per title, what would change before writing it ("Only fill settings a title
  hasn't changed" by default, where a value equal to the app's default counts as unchanged, or "Overwrite
  every title's settings"); it changes only titles you may edit and is refused while a job runs for any title
  in the series. The same tab has **Run new episodes automatically**: turn it on with a spending ceiling
  (pre-filled with $1.00, in US dollars, for all episodes it runs together; it does not need the monthly cap),
  and each episode in the series that has audio or video but no lines (other than one tagged "Test copy") goes
  through Transcribe, Translate, Auto QC and Export on the Jobs queue, one episode at a time, as you, with the
  title's saved settings. The queue starts by itself, so the first episode starts at once unless the queue is
  paused, set to start later, stopped after a failed item, or has another person's items waiting. It stops
  after the first episode for you to check the subtitles and goes on when you press **Continue**; it also
  stops, with the reason, when an episode fails (fix it and Retry on the Jobs page, or Continue to skip it)
  and when the ceiling is spent (raise it to go on). Each translation run is capped to what is left of the
  ceiling and is refused up front when its estimate is above it. Turning it off withdraws episodes that have
  not started. Anyone who may edit the series can turn it off, but only the person who turned it on, or an
  admin at the PC, can change the ceiling or press **Continue**, because the episodes run as that person.
  The same tab has a **Speakers** setting: **Solo creator (one speaker)** is for a series where
  one person talks alone, so speaker detection no longer splits them into several speakers. If you enrolled
  that creator's voice in the series characters, lines in that voice get that name and lines in any other
  voice stay blank; with no enrolled voice every line gets the one speaker. It applies the next time speakers
  are detected or re-assigned from the saved detection, and lines already labelled are not changed; **Auto**
  (the default) keeps every voice found. The New title, Edit details and Glossary series pickers now list
  every series you can see, one-title and empty ones included. On a phone the breadcrumb and title links on
  the Series pages are full-size touch targets, and an empty Series page or list has a **Go to Library**
  button.
- **Where settings come from** (a title's Translate tab, opened from the title page's side panel): lists each
  title setting a series can set, with its value and whether it is the title's own, the same as the series
  default, or from Settings because the title has none. A series default or a profile is copied onto a title
  when you apply it, so a profile's values show as the title's own.
- **Search and bulk actions**: a global search over every drama's original and translated lines; bulk status,
  **Series…** (put every selected title in an existing or new series, or take them out; private titles going
  into a shared series are asked about first; the library admin's
  bar, like status and lists; picking one of these with the arrow keys does nothing until you press Enter or
  **Apply**), delete (typed confirm) and translate (skips dramas without a key, lines, or
  already running). After **Select**, click titles to pick them. **Shift+click** (or Shift+Space on a title)
  picks every title from the last one you clicked to this one, or clears them when that last click un-picked
  its title, up to 500 at a time. The bar at the bottom has two groups: **Change** (status, lists, series) and
  **Run** (**Translate**, **Add to queue…**, which asks for the step and Tonight, and **Export .zip**, with the
  originals if you turn that on). A button that is off says under it what is still needed. On a phone or in a
  narrow window the bar keeps to the count, **Actions** and **Clear**; **Actions** lists all of this. Status,
  lists and series ask you to confirm before they change anything. Deleting a title, alone or in bulk, waits for a file still uploading to it,
  pages still being added, or novel text or an EPUB still being saved (bulk delete skips it as "an upload is
  in progress"); someone else's save or job that lands on a title just deleted says it may have just been
  deleted instead of failing with an error.
- **Browse by series**: on the Library, open the **Series** link (or go to `#/series`) for a file-explorer
  style list: every series as a folder with its title count, sorted by name, with a search box once there are
  more than six. Click a series to see its titles; the breadcrumb on a series page leads back to the list.
  **Streamers**: give a series a streamer name in its Settings tab (**Streamer**, optional; it suggests names
  already in use, and a name differing only in case joins the existing one). Once any series has one, the list
  opens on the streamers instead, each with its series and title counts and a **No streamer** folder last; a
  streamer opens its series, and a series opens its titles (Library > Streamers > Chime > series). Clearing
  the name moves the series back to No streamer.
- **Series in Library tools**: Library tools > Organize > Lists > **Series** shows one row per series (small covers, its name, how many titles are translated, shared characters and glossary terms, and the sharing control), series with several titles first. A row opens that series' page; the first five show and **Show all** lists the rest.
- **Series in the details popup**: a title's details show its series (linked to the series page) or "No series
  (no shared glossary)". A series Baihe made only to hold one title's own names and terms (made when you
  first save a term on a title with no series) is left out of every series list and shows here as "No series"; the
  names and terms stay in that title's Glossary and come along if you add the title to a real series. **Add to series…** / **Change…** picks an existing series, creates one ("+ New
  series…") or removes the title from its series; it works from away for an admin, and members don't see the
  button. Here, in Edit details and in the title's Glossary, a private title joins a shared series only after you
  press **Add and share**, because everyone can see it there. A title that changes series keeps its speakers'
  names, pronouns and voices, but they are no longer linked to the old series' characters, so a voice you pick
  here no longer changes theirs.
- **Last capture in the details popup**: after the browser extension saves a chapter into a title, its details
  show the line the capture ended with (for example "Saved 69 of 69 pages…") and when, so you can read it
  after the extension popup is gone. **Earlier captures** lists up to four before it; only the newest five are
  kept, and a title never captured by the extension shows nothing.
- **Make test copy**: in a title's details, **Make test copy** makes "<name> (copy)", tagged "Test copy", with
  its own copy of the files, lines, speakers and comic pages, in the same series, so a rerun on the copy never
  changes the original. It keeps the record of which engine and prompt made each line, so a novel's copy
  carries on with the same engine and prompt. It copies the files (check free disk space), leaves out
  translation notes, emotion tags, reading progress and the source link, and is refused while a job runs on
  the original. It works from away too for an admin; members don't see the button.
- **Library tools** (page; the breadcrumb at the top leads back to the Library; its sections are listed down
  the left with the one you pick on the right, and on a phone they are one row of tabs that scrolls sideways):
  export all translated titles as a zip (Organize tab), per-drama export package (with a manifest of what was
  included), translation setting profiles (pick one on New title; each row shows its name, a Default badge and Edit, and its ⋯ menu holds Make default, Rename and Delete),
  voice bank (Organize tab; **Add voice…** (at the PC only) adds a voice straight from a 1 to 30 second clip
  on your computer, with a name, language (Chinese, Japanese, Korean or English), voice engine and optional
  transcript, so a voice can be kept without any title; each row has Play, **Details** (what the clip says,
  notes and language, and **Replace clip** at the PC, after which the cursor is in "What the clip says" to fix
  it for the new clip; titles that already used the voice keep their copy, and applying the voice again gives
  a title the new clip, which its next narration speaks with), Rename and delete; with more than three voices
  a search box and a language filter appear; a new voice starts **Private** (a voice from before that keeps
  whatever it had), and members see only the voices an admin un-ticked **Private** in Details; a private voice
  is hidden from members: they don't see it in the list, the voice picker or its clip, and can't apply it
  (admins and the PC owner see it, marked Private); someone who can't see the title a voice was saved from
  doesn't see that title's name or what the clip says, and gets no Details button for it; the **Save to voice
  bank** box on a speaker says the voice starts private), series and costs (reading history is the History page). It has five tabs:
  Organize (under thin headings Lists, Comics and Maintenance), Voices (every person with a voice print: how many samples went into it, how well each linked
  speaker matches it, and, at the PC, **Retrain** (rebuild the print from the speakers linked to that person),
  **Clear print** (forget the print, keep the person) and **Remove** on a speaker (unlink it and rebuild
  without it); each asks for a second press. Individual samples are not stored, so a retrain rebuilds from the
  speakers still linked and says how many older samples can't be rebuilt), Costs, Backup (Back up with the
  library, database only and one person's items (a closed fold), then Restore, then the automatic backups (schedule) and their
  copies), Storage (how much space is used and free on the drive, the cleanup scan with quality presets
  (Archival, Balanced, Minimal; only regenerable files are removed. Balanced and Minimal also remove the
  voice-only copy a "Separate vocals first" run leaves beside the audio; after that, hearing one line again
  uses the full audio until the next full transcription. Replacing or removing a title's audio removes that
  copy by itself), unused voice clips, **Old source videos** (the source videos of titles that already have
  English lines, older than 30, 90 or 180 days: only titles with no Keep original pin, no job running and the video
  file still on disk are listed, you press confirm for one or all, they go to the Trash where they can be restored,
  and the subtitles and extracted audio stay; the title then shows no source video, so restoring one from Trash
  puts the video back on its title (if the title has no other video by then). Uploading the same video into another
  title is no longer refused as a duplicate once its video is cleaned), the Trash and temp files), whose last fold
  "Folders and files" shows what is using space in Baihe's data folder (the program's own files sit in one closed
  "Program files (protected)" row; an old link to the Data folder tab opens Storage). Away from the PC, Backup and
  Storage are left out, and Voices is read-only. The page opens on the tab you used last. The Folders and files
  view never follows a link or junction when it counts a folder: the folder's size is what is inside it, and the
  folders the links lead to are shown apart as "Linked folder, stored elsewhere" with their own size, and as "plus
  N in linked folders" next to the total. Those are not counted in the folder's size or percentage, and a link, or
  a folder holding one, can't be moved to Trash from here. In library > dramas each title also shows its size by
  kind: originals (source video and audio, uploaded and replaced media, page scans, the novel files), raw
  transcripts, line history (the snapshots in the database) and rebuildable files (what the storage presets may
  remove).
- **Typeset all comics again** (Library tools > Organize, at the PC, and only once the library has a comic):
  redraws the pages of every comic that has translations, the same as Redo > Typeset only on each title, for
  example after an update changed how English sits in balloons. It is free (nothing is read or translated
  again), keeps your English and box edits, asks to confirm, goes one title at a time on the Jobs page (cancel
  any time; running it again is safe), skips titles with no translations or one that is busy, and ends with
  how many titles and pages it redrew and how many failed.
- **Duplicate titles**: uploading a file that is already in the Library is refused ("That exact file is
  already in your Library as …"; a title you can't see is not named), whether it is added to a new title or
  another one; putting the same file back into its own title is allowed as before. Library tools > Organize >
  **Find duplicate titles** lists titles that share a file, a link or a name (one title per line under each
  reason), and changes nothing. Two videos from the same site are not the same link: a link counts only when
  it names one page, and a link's video id counts even where the shown link is cut down to the site. At the
  PC, **Check files** reads every older title's media once, in the background, so those titles can be matched
  by file too; links to titles added from a watched folder or a download are matched after the next Check
  files.
- **Backup and restore**: a line at the top says whether automatic backups are on and when the last one ran. A
  database-only zip (all text, each novel's own text included, but no audio, video or pages) or a full zip with media, streamed to disk. **Restore** takes either file, up to the
  upload limit (Settings > Advanced > Uploads). It reads the file first and shows its kind, date and number of
  titles beside this library's, with the titles the file does not have; only then can you type the confirm. It
  replaces the whole library: edits made since the backup are lost also in titles it holds, spending limits
  and this month's spending go back to the backup's values, everyone signs in again, and auto-run waits until
  you press Continue. Titles and files the backup does not have stay in the previous library beside the
  library folder, and media a backup leaves out is brought back for the titles it holds, also from a copy an
  earlier restore or Reset library kept. A backup of one person's items is refused while this library has
  titles it lacks; add its titles with "From a backup file…" instead. Making a new backup of one person's items
  removes only that person's earlier one. If `sources.db` (tracked series and
  source settings) is damaged, a backup is made without it and says so, and restoring a backup that has one
  replaces it, with the source settings back at their defaults. Signed-in browser sessions from Sources are
  not included,
  nor are API keys, members' own keys and sign-in sessions: enter the keys again after a restore. A full
  backup is read back and checked once written (the job shows the check's progress, and Cancel stops it); one
  that fails the check is removed and the job says "The backup failed its check", leaving earlier backups as
  they were. A file that can't be read (another program holds it, say) doesn't stop a backup: it is left out
  and named, and so are titles whose audio, video or pages are missing from the disk. Automatic backups are on by default (database only, daily; an install that never chose keeps them
  on after the upgrade, and turning them off is a saved choice) and keep up to 11 copies: the newest from each
  of the 7 most recent days with a backup, plus the first copy of each of 4 more weeks (on Weekly or Monthly
  that reaches back months). A few copies are kept on top of those: the newest one with media, however many
  database-only copies follow it, and, while that one lacks files of some titles (they could not be read, or the
  `dramas` folder is a link to a drive that isn't connected), the newest older one that has them. A banner says
  so while many are missing. "Copies to keep" can instead keep only the newest 3 or 2: picking it lists the older
  copies that will be deleted after the next backup and asks you to confirm; copies you made by hand, another
  library's copies and the copy made before the last update are never deleted by it. When automatic backup is
  off, the Backup page says so at the top, and a notice appears once the newest copy is over a week old; the page
  also warns when a backup is a day or more overdue. With "Include media" on, a database-only copy (Baihe makes one before an update)
  doesn't count as that period's backup. They are set up on Library tools > Backup (the schedule, folder, "Back up now"
  and the copies sit there next to Restore); a search for "backup" in Settings links there. Before each
  automatic backup Baihe checks the backup drive: with less free space than 1.2 times the expected copy (the
  last copy's size, or the library's for the first one) the run is skipped, the settings page shows a warning,
  no old copy is deleted, and it is tried again a day later. If the backup folder can no longer be used
  (a `library.db` was left in it or in a folder above it, say), no copy is made and the page and a banner say
  why. If you moved the library's `dramas` folder to another drive and left a link in its place, a backup with
  media follows the link, so pick a backup folder outside the one it leads to; restoring that backup makes a normal
  `dramas` folder on the library's own drive, and the files on the other drive stay there. See `docs/runbook.md` section 3. Baihe records
  which version last opened your library and refuses to start if that was a newer version than the one you are
  running, since an older build could misread the newer data. A library a source checkout opened counts as the
  next release, so an installed copy older than that release refuses it too. The exception is a newer version that never came
  up: Baihe then puts back the copy it made just before that update and starts, and the bell names the folder
  that keeps the library it replaced. While another program, such as a database viewer, has the library open,
  Baihe can't do that: it says so and doesn't start until you close that program. In every other case the
  message names that copy's folder if there is one. Upgrade Baihe, or restore a
  backup made before you updated (later copies carry the newer version's mark too), from the backups folder in
  your Baihe data folder. Restore refuses a backup made by a newer Baihe in the same way and says so, and so
  do importing titles from a backup and restoring one title from an automatic backup copy. If `library.db`
  itself is damaged, Baihe doesn't start and says how to put back the `library.db` from your newest full
  backup; it never tries to repair the file. If your data folder can't be found, for example because the USB,
  external or network drive it is on isn't connected, Baihe doesn't start and names the folder, so it never
  makes a second, empty library in its place: connect the drive and start again. If you moved or renamed the
  folder, run the installer again and enter the folder it is in now. If you deleted it and want to start empty,
  run the installer and answer Yes (with `start.bat`: create the folder again first). An update that runs on
  its own stops instead of asking. If an installed Baihe says it can't tell where your library is, the file that
  names your data folder is damaged: run the installer again and keep the folder it shows. Baihe also doesn't start
  when the `library` folder is gone from a data folder it has used, or `library.db` is gone from a library that
  still has title files: it says what to put back, or how to start empty. Importing titles with "From a backup file…" (Library tools >
  Backup) adds each series as a new "… (imported <date>)" series, unless you tick "Add each series to the one
  of the same name here": then a series whose name matches one you may add titles to joins it (not one that is private in the
  file while yours is shared), its new
  characters and glossary terms are added, a character with the same name stays yours with the two voice
  prints combined (a print from a different voice model is left out), and anything else you already have stays
  as it is. Two more tick boxes appear when the file has them. One adds the file's voice bank (a full backup
  zip only; an entry whose clip you already have in your bank is skipped, even if you renamed it). The other
  takes the file's translation style and engine defaults. API keys are never in a backup, and the monthly cap,
  the Gemini free-tier switch, "Show the comic page to the translator", "Show the cast's pictures to the
  translator", "Allow a hosted Ollama model as the default", the pop-up when a job finishes, the sharing default, folders, App updates and hardware settings
  stay as this PC has them; the result says to enter the keys again in Settings > Engines and keys. A title or
  series that was private in the file is imported private, a title's own glossary comes with it, and an
  imported series has auto-run off. Titles
  imported from a backup made before lines had ids keep their translation notes on the right lines, and comics
  from an older Windows library keep their chapter names, hidden pages and cover pages when the backup
  includes their pictures. Imported
  titles bring their spend history with them, so the Library's "spent" total includes what they cost in the
  library they came from; a call this library already has is not counted twice, and calls dated this month
  count toward this PC's monthly cap (the month's total in Settings then says "includes $X imported"). The
  database inside a backup (and the per-person backup) holds each title's source link as it was imported,
  query included, which can carry a site's sign-in or download token; treat backup files as private. A
  backup's `manifest.json`, the export zip and support reports never carry it. A backup holds the sign-in
  accounts (no passwords, sessions or device tokens). A rebuilt PC gets those accounts back only if the backup
  holds them and the library you restore into had no accounts yet, and then as members with the household rights
  only: run `python -m api grant-admin <email>` at the PC to make yourself an admin again, and give the extra rights
  back on the People screen. Every followed live channel taken from a backup comes back as "Notify me", since a backup file can come
  from anywhere, and one the backup's PC owner had made also with automatic checks off; set them back under
  Live > Followed channels once you are an admin again. A tracked series that would fetch its chapters with
  this PC's browser sign-in (one no account linked or saves) comes back with "Auto-import into" and "Save new
  chapters as CBZ" off, for the same reason; turn them back on under Updates > Checking for new chapters. A backup
  without the sources database, restored into a library with no accounts, keeps this PC's tracked series and
  channels under the PC itself, so a restored account never takes over what an earlier account here tracked:
  a series such an account saved as CBZ has saving off, its channels come back as "Notify me" with automatic
  checks off, and its phone sync and last Grab pages are removed. Every file,
  folder or program path in Settings, the watch folder, the weekly log copy's folder, the automatic backup folder
  and the comic save folder stay as this PC has them, and a file name in the backup that points outside its
  title's folder is cleared. A library that already has accounts keeps its own: each restored title then goes to the account with the same email (or to the PC owner when there is
  none), and so do that person's settings, spending, shared glossary groups, auto-run and queue items (a daily job limit
  set on this PC stays as it is). Before
  you confirm, the card names anyone in the backup with no account here: their notes, bookmarks and reading
  places are not restored, so to keep them add the person in People and access first, with the same email.
  Private titles stay private, the restore summary says how many titles changed owner, and the backup's
  followed live channels pass to the PC owner with automatic checks off. Restoring one title from an automatic
  backup copy matches its owner the same way (by email, or the PC owner when there is no match or the copy
  holds no accounts), keeps a private title private (also one that was private only through its series), and
  the result says how many owners changed. A series deleted since comes back once, with auto-run off, and its
  other titles join it as you restore them. A novel's own
  text comes back from a database-only backup too (not from one an older version made); a different text the
  library has for that title is kept in its `kept_media` folder. Storage >
  Previous library shows the size of the previous libraries a restore kept and deletes them, but not while a
  title in your library still needs a file that is only there. Reset library keeps a copy of the last library
  there too.
- **Keep original files** (a title's Media > Add media tab): when on, the storage scan presets never remove
  that title's source audio and video, uploaded files, raw novel text, raw transcripts or page scans; the
  export zip puts them in the title's `originals/` folder; and deleting an item from Trash that came from the
  title's folder says so in the confirmation. They keep using disk space. Changing it needs the same
  permission as editing the title's details.
- **Open original page**: every page shows the title's source link without its `?query` part, which can hold a
  download token. On the main PC the button opens the link exactly as it was imported or typed instead (a
  video link may need its `?v=`); away from the PC it opens the cleaned link. The full link is never sent to
  household or remote accounts.
- **Comic reader on a phone**: **Add a Comic**, **Read translated**, **Editor** and **Open original page** are
  under **More** in the header. While you scroll or turn pages, a small "5 / 13" badge shows the page you are
  on and fades a moment later (PC and phone).
- **Translation versions**: every translation run is saved with its engine and model; compare versions side by
  side and activate one (the current one is snapshotted first).
- **What Line history keeps**: a find and replace takes a copy too. Beside the 20 most recent copies, the newest
  of each kind always stays, and copies from before a change to a single line (a split, a delete, a line heard
  again) have 20 places of their own, so small fixes never push out the copy from before a re-transcribe.
- **Undo**: line snapshots are taken before risky edits (a force re-translate, an applied merge, a
  re-transcribe, a shorten, a cleanup, new speakers from a detection, activating a version); restore from
  Records → Line history (the 20 most recent are kept; all but the newest 3 are stored compressed, and they
  restore the same way).
- **Drama IDs skip numbers after a deletion, on purpose.** Lines, glossaries and versions reference a drama by
  id, so reusing one could re-attach stale rows or conflict with an older backup.

### Manhua and Scanlate

Detection is heuristic and surfaced for review. A speech bubble is an enclosed light region that doesn't touch
the page edge and holds lettering clear of its outline (a white panel, screentone or an empty white shape is
not one); the ML detector's balloon and text boxes for one balloon become one region; panels are found by
gutter analysis, also on grey scanned paper; regions are read panel by panel, right to left for Japanese and
for any title whose type is Manga, left to right for Chinese and Korean otherwise; long webtoon strips
are sliced at whitespace gaps with a small overlap;
regions are classified (bubble, narration, sign, SFX, thought), their text direction is read from the
lettering, and font style is sampled.

**Open folder** (every title's header, in the Guided and All tools views, on the main PC only) shows the
title's files in File Explorer: `library\dramas\<title number>` in the data folder, which is where a comic's
pages, `reader_cache` and Scanlate files live too. When Baihe runs as a background service it can't open a
window, so the button shows that folder's full path with a **Copy path** button to paste into File Explorer,
in a notice that fits the bottom of a phone screen.

Comics are translated on the Comic page, not in the Workspace's Translate, Review and Export stages (those
show "Comics are translated bubble by bubble in the reader" with a **Start reading** button). The page's **Translate** button
opens the Translate panel at the right of the pages on a PC (a sheet on a phone); its **×** closes it and the pages do not move. The Comic page loads a smaller JPEG copy of each page (made the first time the page
is opened and kept in the title's `reader_cache` folder) so pages appear faster over a slow link; the Editor
still uses the full-size file.
**Read translated** (on the Comic page) takes a title, its language and a chapter link, makes the comic, saves
the pages and opens the reader; Baihe translates from the page you are on while you read, translating straight
away with no glossary step. If the import fails, the reader says why and links to the job on the Jobs page; a
refusal such as the title limit shows its own reason in the form. On the Library card the comic shows
"Translated 4 of 12 pages" once translation has started. It does not yet load the next chapter by itself.

While you read a comic that already has translated pages, Baihe translates the next 3 pages in the background
so they are ready when you turn the page. It does this only for a title you have already started translating,
uses the engine you picked, and stops when you leave the page. With a paid engine it only runs while a monthly
cap is set in Settings, and it counts against that cap.
**Page menu**: hold a finger on a comic page (or right-click it) for **Save picture**, **Share picture**
(where the browser can share files, as phones do) and **Set as cover** (needs upload rights); it uses the
picture as shown, typeset or original.

**Read marks**: reaching a comic chapter's last page marks it read, shown as a tick in the chapter list; a
bookmarked chapter shows a star. **Next unread** in the chapter row jumps to the next chapter without a tick
(after the last one it goes back to the earliest unread). In **Chapters & pages** (the ⋯ button): **Mark
read** / **Mark unread**, **Bookmark** / **Remove bookmark**, and **Mark this and earlier read**. The marks
are your own: each sign-in account keeps its own ticks and stars, and at the PC without sign-in they are the
PC's. Marks made before accounts had their own went to the PC and to each admin account as a starting point.
Deleting an account deletes its marks.
- **Cover pages**: in **Chapters & pages**, type page numbers of the chapter (1-3, or 1, 4) and press **Mark as covers**. A cover stays visible as drawn, is marked "Cover" in the reader, and automatic Translate and Scanlate runs skip it; **Clear covers in this chapter** undoes it. None is marked by default. For Quick read from the phone, **Settings > Translation > Quick read cover pages** names the pages to leave as drawn (empty keeps the automatic check of page 1, which leaves titles and logos as drawn but still translates a caption that reads as a sentence: ten or more letters with a comma or full stop in it). When a chapter's first pages look like a cover (no spoken balloon, at most two lettered regions, once they have been read), the sheet also offers **Looks like a cover: mark pages …**; nothing is marked until you press it.

**Your own reading data**: where you stopped in a title (the Continue shelf, the Library's Started and
Finished, a comic's resume page), your reading history (**Clear reading history**, which is a PC-only button,
clears only the history of the account you are on, or the PC's), your personal notes on a title, and how you
set the comic viewer for it (mode, direction, fit) are kept per sign-in account, and at the PC without sign-in
they are the PC's. A comic or novel opened at a page named in its address (a link, a tab left open, a comic's
chapter list) keeps your earlier place until you go to another page. Before this, everyone shared one set; it
stayed the PC's and each admin account started from a copy of it, and other accounts start empty. Deleting an
account deletes its reading data. The
new-chapter notices (Sources > Notifications) and the Library's "new chapters" badge are yours too: dismissing
a notice hides it for your account only.

**Reading filter and unread count** (Library): the **Reading** box beside the status and quick filters shows
only titles that are **Unread**, **Started** or **Finished** (by how far you have read, watched or listened;
99% counts as finished, as on the Continue shelf) or that **Have new chapters**; a comic's card shows how many
of its chapters have no read mark of yours ("3 unread chapters"; the count follows the account you are signed
in with).

**Double page** (View settings, in the one-page-at-a-time modes) shows two pages side by side, the first page
on the right for right-to-left reading. It is set to Automatic by default, which turns it on whenever the
window is landscape and at least 900 px wide, and it can be forced on or off. **First page alone** keeps the
cover by itself so the pairs after it line up; a page that is already wider than tall, or a tall strip (at
least twice as tall as wide), is always shown alone. Arrows and taps turn a whole spread, the counter shows
both page numbers, and the choice is saved with the title's other view settings.

**Panel by panel** (View settings, one page at a time) zooms to one panel at a time: each tap or arrow goes to
the next panel, then on to the next page's first panel, and going back opens the page before on its last
panel. Rows of panels are read in the direction the **Right to left** setting gives. While it is on, pages
show one at a time even when **Double page** is Automatic; set to Always two pages, pages show whole in pairs.
Panels are found along the gutters between them, slanted ones too on black-and-white pages; a page with fewer
than two clear panels (webtoon art, a cover, a splash page) and a tall strip show whole. A panel too tall to
zoom into (as with **Fit** set to width) is scrolled to instead. The choice is kept in this browser for every
title.

**Tap to hide the bars**: tapping the middle third of a page hides the reader's top and bottom bars, the app's
header and, in the Android app, the Studio | Grab strip, for a clean full-screen page; tap the middle again to
bring them back, or press Tab or Esc (they also return when you leave the reader). The outer thirds still turn
the page. A page you have zoomed stays at that zoom when you turn to the next one, starting at its top.

**Auto-scroll** (View settings, in vertical scroll): Slow, Medium or Fast makes the page glide down by itself
so a long strip can be read hands-free; touching, wheeling or pressing a scrolling key stops it, and it starts
off each time you open the reader. Quick read (saved manga) also remembers the reading direction per site: a
new series from a site starts in the direction you last chose for that site.

**Low data** (View settings in the comic viewer, this device only) loads smaller pages, about 720 px wide and
more compressed, which cost a fraction of the data. **Auto** (the default) uses them when the browser says the
connection is mobile data or its data saver is on, which only some phone browsers report; **On** always uses
them, **Off** never. The pictures keep their shape, so text boxes still line up. Quick read in the phone app
and Live are not covered yet.

**Tap zones**, **Background**, **Show page number** and (on a phone) **Keep screen on** are also in the comic
viewer's View settings, and also this device only. **Tap zones** picks where a tap turns the page: **Thirds**
(the middle shows or hides the bars), **Left / right** or **Off** (a tap only shows or hides the bars).
**Background** sets the colour behind the pages (White, Grey, Black, or Follow theme, the default).
**Show page number** controls the small page count that appears when the page changes. **Keep screen on** and **Crop borders** are on by default (on a phone, the screen stays awake while you read; empty page margins are trimmed) and can be turned off. The English as I read choice is on the series page only.
**Trim ad strips** (Japanese titles only, off by default) trims a strip along any edge where the same marks repeat on
several pages of a chapter, such as an ad or a publisher header, and a wide title strip along an edge of a single page that is parted from the art by a blank line. A title's found strips are kept on this device and reused in its other chapters. A page where a text box reaches the strip, or that lacks the strip, stays whole.
**Already in your Library**: while you type a title or paste a link in the New title form, Add a Comic or the
Sources "New title…" box, Baihe lists the titles you can see that have the same name (ignoring capitals and
spacing) or the same link, each with a link to open it. It is only a warning; you can still add a separate
title.

**Add a Comic** (on the Comic page) makes a comic title and fills it from a pasted **Link**, picked
**Images**, a **CBZ** file or a whole **Folder** (a folder's pictures are added in name order, subfolders
included, except folders whose name starts with a dot and the thumbnail, recycle and snapshot folders a NAS
adds; images, CBZ and folder need upload rights), and sets the **Reading mode** the title opens in. A CBZ
that unpacks to more than 20 GB is refused.
1. Upload page images or PDFs (PC only; optionally "Slice tall strips").
2. Pick, when the title has chapters, this chapter or all chapters. Advanced holds the **AI engine** and
   **Translate captions on the art**, and **Text detector**: Auto (the ML detector
   `ogkalu/comic-text-and-bubble-detector` once it is downloaded, else the free OpenCV heuristic), OpenCV
   heuristic, or ML model (downloads once; needs `transformers` and `huggingface_hub`). Which ML detector that
   is comes from Settings > Translation > Translation style > **Comic balloon and text detector**: Auto (the
   Koharu high-res detector for Japanese pages when it is installed and the GPU is on, the live detector
   otherwise), Live, or Koharu high-res for every language (it missed much of the Korean and Chinese text on
   the test pages). Koharu needs its model under Diagnostics > Packages and installs; without it the page is
   read with the live detector and its run notes say so. The OCR backend is the one in Settings > Advanced >
   Offline, paths and limits > OCR; **Japanese comic text reader** (same section) picks Hayai OCR or manga-ocr
   for Japanese pages (Auto: Hayai OCR when installed), and Chinese and Korean pages use RapidOCR.
3. With no page uploaded yet the panel shows only the upload; the translate controls appear with the first
   page. **Translate the rest** (for the chosen chapter or all chapters) detects, reads, cleans, translates
   and typesets each page, skipping pages that already have text; **Start fresh…** (beside it, on phones too)
   redoes this page, the chosen pages, this chapter or all pages after a confirm, replacing their text;
   Translate the rest is the way to carry on a partly done chapter. **Translate captions on the art** (on by
   default once the models it needs are installed) also paints out large lettering drawn on the artwork and
   sets the English in the same colour and glow, in a regular face when the original strokes are thin (needs
   RapidOCR or PaddleOCR, and the LaMa-manga model; about 5 seconds per caption). A caption cut by the page break is translated as one line and the English split
   between the two pages when one run (**Translate the rest** or **Start fresh…**) translates both. The
   English starts at the size of the original lettering and is set smaller when it, or a word, doesn't fit its
   bubble; before shrinking, a speech balloon's lettering is first set in a slightly narrower line (on by default). Cleanup erases only inside a bubble's outline, so the outline and the art around it stay. If a
   redone page can't be typeset, the reader and the export show the original page, not the old translation. In
   a narrow balloon a long English word is split with a hyphen rather than shrunk to tiny letters. A speech
   balloon too cramped for its English gets a shorter English from the engine (it is trimmed, never cut, and an
   answer that cuts too much is not used). Balloons are lettered in the bold face; lettering colour taken from a
   pale original that would be hard to read is deepened, or falls back to black or white. A balloon the engine
   only echoes back or answers without words is left as drawn, a Chinese sentence the detector took for a sound
   effect is translated like a sign, a stray "!?" or dash joins the text of its balloon, and caption lettering
   that runs past the page edge is moved inside. Settings > Translation > Translation style > **Translate comic sound effects beside the art** (off by
   default) also translates sound effects and art lettering the app is unsure about into a small English word
   beside them; left off, they stay exactly as drawn. **Erase comic lettering with the Hi-SAM text model** (same
   section, on by default) finds the lettering pixels with a model instead of a darkness threshold; it needs the
   model (Diagnostics > Packages and installs > Hi-SAM text mask, about 1.4 GB) and about 5 GB of graphics
   memory, and until then, or when memory is short, pages are erased the usual way and the run notes say so.
   **Set comic balloon text in one rectangle** (off by default) gives even lines in a smaller size instead of
   following the balloon's outline. **Read the whole comic chapter before translating** (on by default) costs one extra request
   per chapter: it writes a short brief of who speaks and what happens that every page carries, kept for re-runs.
   **Match the original lettering colour in comic balloons** (on by default) sets the English in a real colour
   the original used; a colour set by hand on a box wins. In Japanese, Korean and Chinese comics a person's name keeps its honorific
   (Tanaka-san, Minho-nim), a role word such as "husband-sama" becomes polite English, and a form the series
   glossary names is used as written. Where the lettering face has no accented letter the plain letter is used.
4. Read the result with the **Typeset pages** view setting, then Export ZIP or PDF. The export follows that
   setting (off exports the original pages) and says which pages are untranslated.

**Glossary and cast.** Scanlate translates with the title's series glossary and the series' cast: everyone's
name and pronouns, and the notes (how they speak) of the first 20 people who have one, go with every page, so a
character keeps one name, one he or she and one manner of speaking. The Scanlate panel's Engine and options
section, the comic's **⋯** menu and the page that says comics are translated in the reader link to **Glossary
and characters** and to **Cast**. A title with no series has neither: the Cast panel offers to create one.

**Cast** lists the people of the series, shared by every title in it. Add a person with their pronouns, a note
(its first 300 characters are used), and, under Aliases, every way the comic writes their name (the name itself
first, then nicknames and titles), separated by |, which is how the text on a page is matched to them. **Add picture**
then opens a page of the comic: put the box over one clear view of the person (drag it, tap the page to move it
there, drag a corner to size it) and press **Use this picture**. The picture is a small copy kept with the
series, so it stays when the page or the title is deleted; **Change picture** also offers to remove it, on the
PC. While Settings > Translation > Translation style > **Show the cast's pictures to the translator** is on (the
default) and pages are sent as pictures, up to 8 of these go along with each page, the people its text names
first, so the translator can tell who is on it. They go to the same model as the page's picture. A page that
could pass your monthly spending cap with them, or that the model refuses with them, is translated without them,
and an engine that takes no pictures gets the names, pronouns and notes only. When two places disagree, the
glossary decides the spelling of what it lists, the cast decides who someone is, their pronouns and any other
spelling of their name, and what earlier pages settled on only fills in what neither says. Pages already
translated change when you translate them again.

A text box can be fixed on its own: its English, position and size, font size and style, its kind, and its
colour (left unset, the typeset text is white on a dark balloon and black otherwise), with undo of the latest
changes on that page (the last 50). The comic editor is the page `#/comic/<id>/edit?page=N`: pick a text box
on the page, drag it, drag a corner to resize it, or change its English, font, kind, size and colour in the
side panel and press **Apply**; each drop or Apply is one change. What you type stays with its box until you
press **Apply**, also when you move the box or work on another one. **Kind** says what the text is, which
changes both how it is translated and how it is typeset: **Speech** and **Thought** fit the text to the
balloon's outline, **Narration box** and **Sign** to the box, **Art text** paints out lettering on the art and
re-letters it, and **Sound effect** is lettered across the box (the automatic run leaves sound effects it finds
alone; one you set here is translated and typeset). After changing it, press **Translate again** to have the
English fit the new kind; lock the box to keep the kind when the whole page is read again. **Draw** (left of
the page) lets you drag a rectangle for a new text box, up to 200 on a page, which is then selected; a new box
is **Speech** until you pick another **Kind** and press **Apply**; **Brush** (under Draw) drags the same
rectangle over a bubble the run missed, then reads and translates it (two **Undo** steps: the read, then the
box); **Mark checked** ticks the page as proofread (the mark stays on the page, **Checked** takes it off) and **Next unchecked** jumps to the next page not ticked yet;
**Find and replace** (top right) changes the English in every text box of the title: type the text, press **Preview** to see how many boxes on how many pages would change, then **Replace all**; **Undo last replace** puts back the boxes it changed unless you edited them since (the changed pages are drawn again);
**Remove** paints over a leftover mark and **Clean painted area** paints just that spot out and redraws the page (**Undo stroke** drops the last stroke before that; **Restore** paints the page back as downloaded where a clean went too far; the ring shows the brush size); **Delete box** removes the selected one; **Undo** takes back the latest (a deleted box returns as it
was), **Show Original** shows the page without the typeset text, **Preview text** draws over the page where each
line of English will sit, without waiting for the page to be drawn (boxes whose text only fits very small are
outlined in orange), **Previous** and **Next** change page, and
**Save page** re-renders the typeset image. **Editor** on the Comic page opens it at the page you are reading. **Back to reader** returns to the Comic page. Leaving a page while
a box has text you haven't applied asks first and names the boxes: **Apply** saves them all, **Discard** drops the text.
With **Text** on, tapping a text box on the Comic page opens a sheet with that line's original (**Copy**
copies it) and its English; **Save page** saves the change and re-renders the page, without leaving the
reader. Text the app leaves as drawn, such as a sign or a big sound effect, isn't changed on the picture: tap it in
the reader to see its English in a small pop-up. Each new text is one small translation, asked for only when you tap.
**Show Original** on the Comic page switches the current page between its typeset and original image.
A change is refused, never saved over, when a job or another edit wrote the page after you opened it. The page
is then loaded again and the text you typed stays in its box, unless a job replaced that box: check it against
the page as it is now, then save it again. Undo is refused the same way when something else changed the page
after your edit.
Re-render the page to see the change in the typeset image.

The Chapters & pages sheet can also list the source's chapters and import one. On a title saved before
chapters were recorded, which reads as one list, open the sheet at the first page of a chapter and press
**Start a new chapter at page N** (the name is optional); the pages from there to the end of that run become a
chapter you can pick, jump to and read on its own.
Limits: the CV detector misses borderless or irregular bubbles; text is erased with the LaMa-manga model when
its weights are downloaded (on the GPU when Settings allows GPU use and the region clearly fits beside what is
already loaded there, otherwise on the CPU; Models in memory lists it while it holds GPU memory), otherwise
with OpenCV's inpainting (weak on patterned backgrounds); text is horizontal only; OCR crops slightly inside
the bubble border, so check the source text. With Tesseract, vertical Japanese and Chinese read far better
when its vertical language packs (`jpn_vert`, `chi_sim_vert`, `chi_tra_vert`) are installed. With RapidOCR,
vertical columns are read right to left and furigana beside them is left out of the source text.

## Metadata & site tools

### Browser extension

A Chrome/Edge extension that sends the page you're reading into Baihe and draws the translation over it. It
also reaches pages an adapter can't (`blob:` images, site-unscrambled readers, signed-in pages) because your
own browser already did that work. Turn it on in Settings > Connections > "Browser extension", load
`extension/` unpacked (`chrome://extensions` > Developer mode > Load unpacked) and paste the token. It talks
only to `127.0.0.1`. Pages of one title are translated one at a time, each with the context of the page that
finished just before it: that follows the order captures get their turn, not page order, so a page sent out of
order (or racing another) reads the wrong neighbour's context, and one that waits over 30 seconds behind a
slow engine is translated without context. When several pages are sent at once, each is drawn on the reader as
soon as it is done instead of when the whole batch is, and the next page is read while one is being
translated. When the bridge starts, it loads the balloon detector and the text eraser in the background (only
if they are already downloaded), so the first page doesn't wait for them; this keeps them in memory while
Baihe runs. Details: [`browser-extension.md`](browser-extension.md). On another computer in the household,
make a token under Settings > Extension and Grab devices, load the same folder, and in the extension options enter the
household address and the token.

**Baihe Grab (Android).** Before you open a page, Grab lists the sites Baihe can read; tap one to open it.
Sites you sign in to inside Grab (including ones that sign in through a second site, such as YouTube or
Twitch) stay signed in on the phone, shared with the Studio tab; a site that refuses sign-in inside an app's
browser, such as a Google account page, cannot be signed in to here. A full-screen pop-up ad with Close and
"don't show today" buttons is closed for you while you browse (never during a grab). The bottom buttons are Save (saves this
page's pictures to a title), Save chapters (the same for this chapter and the next ones) and Read now
(translates the page and shows it with nothing saved). Grab's More button opens a bottom sheet in sections:
This page (Translate, Bookmark this page), This series (Track this series, Save
whole series), My lists (Site list, which opens the list of sites Baihe can read once a grab has finished, Show this page as titles, which shows the open list page's titles (and, on sites that offer it, This week, All time and Latest) as the app's own screen with a tap to open one in Grab, Recent and bookmarks, Saved chapters, Queue and
history), Send to Baihe (Pictures from my gallery, Send video, Start Live here) and App. A status message now shows in full and a tap dismisses it; before Grab is set up, the site list has a **Set up Grab** button. Recent and bookmarks is one screen with three lists: Where I left off (the page last read on each site, from any of your phones, asked from your PC), Recent on this phone and Bookmarks. Each is a plain line with the full name: tap it to
open it; the small cross drops a bookmark or recent page, Back is the arrow beside the title, and Bookmark the open page adds the page Grab is showing (More > Bookmark this page
adds it too, and reads Remove bookmark on a page already saved). Recent has a Clear button, and the cleared list can be brought back with Undo for five seconds. Bookmarks and Recent are kept on this phone, not on your account. The
Android app has one icon. Baihe Grab opens from a long-press on the Baihe Studio icon (Baihe Grab), from a
link to another site tapped in Baihe, or from Android's Share on a link or images. Sharing a screenshot or
picture to Baihe Grab asks for a title to save it to, or **Read now** (the Quick read), which translates it
and shows it right away with nothing saved. Open a comic site in it, press Save, and the chapter's pages go
into Baihe like the extension's Auto title. Pages saved by Grab or the extension are filed under their
chapter: the number comes from the page address, else from the page's headings or tab title (第12话, 12화, Ep. 7,
Chapter 7), and the chapter list shows the name the page gives that chapter; a page that names no number
becomes one "Imported <time>" chapter per capture. A title also takes the author, summary and cover the page
declares while its own are blank, so nothing you typed or uploaded is replaced. In Grab's More > Settings (a
screen of its own, with a back arrow and thin lines between its groups: Connection, Quick read, Check what Grab photographs, English lettering, Block more sites; the on/off choices are switches, Size and Typeface are one row each, the blocked sites save when you leave the box, and once connected the Connection group is one line, "Connected to <host>", with Change) enter the server address
(https; when it is empty and Studio's address is https, it is filled in) and a key that starts with `baihe_dt_` (once a key is saved the empty field says so and keeps it; a
new address needs the key typed again): a member makes it in Settings > Extension and Grab devices, and an admin makes
it at the PC in the same card ("Add a computer for the admin account") and copies it to the phone, since it is
shown once. A key you used in the last 30 days that will stop working within a week puts one entry in your
bell (yours only), with a link to Extension and Grab devices to make a new one. In Grab, More > Translate this page
shows the site you are browsing in English with Google's free page translator (it stays on while you move
between pages; More > Show original page turns it off), and it switches itself off when you press Save, Save
chapters or Read now, so those always use the site's own page; the translator is Google's, so the page's text
is sent to Google while it is on. Grab does not load the common ad networks at all, whatever DNS the phone
uses (a Pi-hole only helps on its own network with Private DNS off). Grab scrolls the page first so lazily
drawn pages load, and leaves out reaction emotes, avatars and ads (by their markup, or small square pictures
repeated at one size that are far smaller than the chapter's pages), and the server translates each page as it
arrives. The menu entry **Save this chapter fresh** forgets this chapter's saved pages on the PC and on the phone, then saves it, so nothing comes from a cache (if the PC does not answer, nothing is cleared or saved; a PC too old to know the clear saves it anyway and says it could not clear). Sites that Baihe has to photograph need Baihe on screen: the status line says so, and if you switch to another app the grab waits (a notification says "Grab is waiting", up to ten minutes) and carries on when you come back, without that time counting against the grab's nine-minute limit. **Save chapters** saves this chapter and then follows the page's next-chapter link (same site only)
for the number you pick, up to 20; it stops at a chapter that sent nothing, and the button reads Stop while it
runs. After Save or Save chapters, when the PC kept pages with lines that came back without English (no engine
ready, the engine refused or failed, or lines it left empty), the closing line says how many pages, with the
PC's reason when it gives one. The same question (Save chapters, where Add to queue is a button beside Start now) has a tick box, **Keep going
until the last chapter**, which asks you to confirm (up to 500 chapters, with the time and cost) and then
follows the next-chapter links until the site has none or the next chapter was already grabbed by an earlier
run (the queue lists it as "to the last chapter"). Keep going stops at, and Save whole series leaves out, a
chapter this phone already sent in full (every page with English back; a novel chapter once it is saved),
remembered apart from Queue and history, so Clear history does not make them grab it again. **Read now** (a
Quick read) reads the page without saving it: the PC translates and redraws the pages and Grab shows them one
after another, with nothing added to the library. A balloon cut between two joined pictures is read once across the cut and lettered whole in both; a picture with text on its cut edge can wait up to 45 seconds for its neighbour (about 8 seconds at the end of a chapter). The temporary pages stay after you close the reader, so **More > Open reader** (and a "Last Quick read" line on Grab) open them again, until the next Quick read starts or the app is restarted. Turning the phone keeps your place on the page. In
that reader, pinch or double-tap to zoom (in up to four times, drag sideways while zoomed; out to half size to
see more of a page at once), the volume keys scroll most of a screen down or up, and the screen stays awake.
Once you are halfway through a chapter (or three pages from its end, if that is sooner) and the site has a
next-chapter link, Quick read fetches and translates the next chapter into the same reader, one chapter ahead
at most (on a billed engine that chapter is paid for even if you stop reading); it stops when the spending
limit is reached, and the switch in Grab's Settings turns it off. It uses your engine and spending limit
like a saved Grab, and a page the PC could not translate is left out. A saved Grab also cleans and typesets each page as it saves it, so the title opens with the English drawn in. On a site that blocks reading its pictures Grab photographs the screen; "Save the photo of each page to the gallery" (Settings, off unless you turn it on) keeps each photo in Pictures/Baihe, one folder per grab, in page order, for checking what was captured; "Delete all Grab photos" under it removes them in one tap, with no confirmation. Quick read reads the small captions on a page only when it has
up to 4 balloons (title pages, banners and splash art); on a Korean page it also reads a small or medium sound word drawn on the art when it is one to four Korean syllables, and leaves big sound words and anything else as drawn, and the PC keeps its text reader on the GPU for five minutes
after a Quick read, freeing it earlier only when a starting GPU job would not fit beside it. On a novel chapter (a page of text with
no comic pictures, Chinese, Japanese or Korean) Quick read translates the text on the PC in parts and shows it
as plain text that is kept nowhere; the volume keys scroll, and Cancel stops the rest. **Read aloud** in that
reader reads the English text with the phone's own voice (Android's text-to-speech, at 0.9 speed, nothing sent
to the PC), highlighting each sentence and scrolling to keep it on screen, and carries on into parts that
arrive while it reads; Pause (or switching away from the reader) stops at the sentence being read and Resume
picks up there, and while it reads the volume keys set the voice's volume instead of scrolling; it reads only
the open chapter, with the screen on, and a phone with no text-to-speech voice says so instead. Save (and Save
chapters, up to 20, which follows the page's next-chapter link) on a novel page saves each chapter's raw text
into a novel title, found or made from the page like a comic's, where the PC's novel tools translate it; a
chapter already saved is not added twice. When the last chapter of a Grab run has been saved to a novel title
with no lines yet, Grab asks the PC to translate it by itself (text, lines, names, translate, on the engine
the server picks for your account, held to the same limits and rights as the Translate-after-import tick).
When the novel already has lines, the chapters Grab added are put at the end of its text (a run that only
found chapters already saved asks for nothing), only that new text is cut into lines, and every line still
without English is translated, including earlier chapters you had not translated yet (as Translate on the
title does, within your monthly limit); lines that already have English are left as they are, and nothing is
queued when there is nothing new. If the text was pasted, edited or cut, the new chapters are not added (add
them in the Media tab), and Grab says so. The status line then follows it (waiting, preparing, translating,
translated, or stopped with the reason) until it finishes or stops; after 30 minutes it leaves the rest to the
Jobs page on the PC. It needs the Start jobs right, shows only your own titles and has no buttons. A link to
another site tapped in the main Baihe app opens in Grab instead of Chrome (Google sign-in pages still open in
Chrome). A video taken full screen in Studio turns the phone sideways and back when you leave it. A Studio |
Grab strip at the top of both screens switches between them: each keeps its page, and a grab that is running
keeps going while you look at Studio. In Grab, More > Send video to Baihe sends the open video page's link (a
video site such as YouTube or Bilibili) to Quick video translate on the PC, which downloads, transcribes,
translates and exports subtitles with the profile chosen there; it needs the Import from a link and Start jobs
rights. Only the link goes: your logins in Grab stay on the phone, so a video that needs a login will not
download. In Grab, More > Start Live here asks which language the stream speaks (Chinese, Japanese or Korean)
and starts Live captions on the PC for the open stream page, with the PC's default models; it needs the Import
from a link right, and a paid engine needs its own right. A link shared to Baihe Grab from another app while a
save is running asks whether to add it to the queue or open it now; the queue holds pages from different sites
in one list and each row names its site, and a page added while a save runs starts by itself when that save
ends. In Grab, Save chapters > Add to queue lines up this chapter (and the ones after it, up to 20) to be saved after
the grab that is running; the queue runs one after another until you press Cancel or Stop, or until the PC
refuses a chapter (a spent monthly cap or a refused key) or the phone cannot reach the PC or the site, which
stops it and keeps its chapters waiting, the one that found no connection first, and
More > Queue and history opens a page of its own (it also lists the Quick reads still working on the PC, each
with Drop, which stops its pages that have not started): what is waiting (a small cross to remove, Start the queue beside the title, Back as the arrow)
and the last 50 runs with how each ended (Clear history at the right of the heading, with Undo for five seconds), tap a row to go back to where it started, and Read
again on it asks the PC for the Quick read again (it costs no tokens while the PC still remembers the page, 14
days) and keeps nothing on the phone. Leaving the reader while a chapter is still being translated does not
stop it: Grab shows "Reading: 12 of 54 ready" (tap it, or the Open reader button, to go back to the pages so
far), Back in Grab keeps a running read going and shows Studio instead of closing it, a notification says when
the chapter is fully ready, and More > Stop translating cancels it; a chapter that has finished is dropped
when you close its reader, and the next chapter is only fetched ahead while the reader is open. Pinching in
Grab's own web view zooms the site. Cancel (in Grab or in the Quick read reader) cuts the requests to the PC
at once instead of waiting for the page being redrawn, and tells the PC to stop. The PC remembers each
translated Quick read page and novel part for 14 days, kept across app updates (in a size-limited cache that is not a saved series), so
reading or grabbing the same chapter again costs no tokens; a page that came back with an untranslated line or
a warning is not remembered. Clearing that cache from a phone (Grab settings) clears only the pages you were
given, even ones someone else read too, and the size it shows is yours; an admin's phone clears and counts
everyone's. **Screen translate** (Grab settings, Start) puts a floating EN button over any app: tap it and the English of what is on screen is drawn over it until you tap the screen. It reads only on a tap, and nothing is saved: no screenshot, no gallery, no Library, no cached page. The whole screen goes to your PC for the read (and to a hosted engine, if you use one), and you pick the language on screen in the same settings. Set **What a tap reads** to **A box I drag** and a tap dims the screen so you can drag a box around a card, a comment or some text: only that box goes to your PC, and only its English is drawn. Android asks to display over other apps and to share the whole screen each time you start it; Stop is in the notification. In the Quick read reader, press and hold a page and choose Send a report (with an
optional note) when a page came out wrong: the redrawn page, what the PC read and translated on it, the
picture's address and the chapter go to the PC, and an admin finds it in the problem reports list. **Redo this
page** in the same menu reads the page again; when the new read has more untranslated lines or warnings than
the page shown, the old page stays and a message says so. When pages of a Quick read fail on the PC, the
closing line names each one by number with its reason. In a Quick read a single pure black or white page among
drawn ones (an intermission page) is kept; flat pages that come several to a batch, alone, or in any other
shade are still taken as not drawn yet, and a saved send refuses every flat page. A batch the PC's page filter
turns down whole (a run of banners, say) no longer stops the PC downloading the rest of the chapter's
pictures; only two such batches in a row of pictures the PC downloaded itself (a sign the site gives it
stand-in images) send the rest up from the phone. A Quick read is not queued. It is a release build (not
debuggable), signed with the same key as earlier builds so phones update in place, from the Android APK
workflow, which runs by itself when a merge changes the phone app.

### Online

Online in the menu (and in the phone's bottom bar) is for series you read on sites without adding them to the
Library. Its switch is Browse | Tracked series | Updates | Recently read, and it opens on Browse.

**Tracked series** (called Tracking or Following before) is a cover grid of the English series you read online and only track: tap the heart on a
series from an English site in Browse and it lands here, with where you stopped and how many chapters are new. Nothing
is imported or translated, and no Library title is made. **Untrack…** removes it. A title that is in your Library and
tracked for new chapters shows a **Tracked** tag on its cover instead.

A title added from a series page in Browse starts with that page's summary and its genres as tags. Its Details show a small icon, with a tooltip, for how it was added: Browse, Grab, the extension or a pasted link.

**Updates** (the third tab of the Online switch, on the PC and the phone) is one list of everything new under day headings, newest first: the new chapters of tracked series
(several chapters of one series are one row) and your own followed Live channels that are live now or have a
stream scheduled. The chips All, Comics, Novels and Channels narrow it. A chapter row has **Read** (on a site the app reads itself, the first unseen chapter; on others the series
in Browse) and **×** (Dismiss, with an Undo line); a channel row has **Open** (the Live page). **Check now**,
at the top right, looks for new chapters; the list reloads by itself when a check ends. Under the list, **Update
settings** holds the check interval and Auto-import, and **Checking for new chapters** lists each tracked series with its last check,
"Auto-import into", "Save new chapters as CBZ", "Move…" and "Untrack…". If a list fails to load, Updates says so with
**Retry** instead of "Nothing new", and an empty Updates page links to **Browse for a series** (to **Follow a
channel** when site search is off). **History** (the last tab of the Library | Series | History switch at the top of Library) lists the titles you opened under day headings with
a button that opens the title the way its card does (**Watch**, **Listen** or **Read**), a search box and, on the PC, **Clear history…** (it keeps where you left off in each title); it moved
out of Library tools, which links to it. If a refresh of History fails, the list stays and a banner says "Showing the last results" with **Try again**. A member account can
track at most 100 series ("You are already tracking 100 series"); the owner has no limit. What you track is
yours: other members don't see your series or their new chapters, and you don't see theirs; the owner and
admins see them all. Tracking a series someone else already tracks adds it to your list too, and untracking it
takes it off only yours. **Recently read** (the last part of the Online switch) lists the chapters you opened from
there on this phone, newest first.

**Browse** has two tabs. **Sources** has a switch,
"Search by title" or "Paste a link", and a name typed into Add opens it with the search already running. Search asks each set-up
source for the title (each source is paced, so it can take a minute, and Cancel keeps what already came back);
picking a result opens its chapter list, where you choose chapters to import into a title or save as CBZ and
can start tracking the series. On MangaK and Rawkuma each chapter also has **Read**: it opens the chapter in the app's own reader without importing it or adding the series to the Library; the PC loads the pages as you go, a few ahead of the one you are on. Paste a link previews one page without importing anything (a "Check" reads it
once and shows what it found), then imports it. "Will this site work?" reads one page and says whether it can
be imported; where Baihe has the site's terms on record it shows them as information and never refuses because
of them. New chapters are on the Updates page. "Auto-import
into" (under Checking for new chapters there) picks the title that receives a series' new chapters; with it off they are only
listed. A title that a tracked series is linked to shows a badge on its Library card ("3 new chapters") for the
new chapters a check found; the badge goes when you dismiss them in Updates. "Untrack…" asks first. When a site
dies or drops a series, use **Move…** on it (in Tracked series, or in Updates under Checking for new chapters),
**Move to another site…** on its page when that fails to load, or **Continue from another site…** on a saved
manga series. Baihe searches your other sites for the same series and ranks the matches; pick one, check which
chapters match, which stay only on the old site and which are new, then confirm. The Library link, tracking,
auto-import and CBZ settings, and your place in this browser carry over by chapter number; saved chapters stay
where they are and new ones are saved beside them. Nothing is deleted, a failed move changes nothing, and
**Undo move…** puts it back for 30 days. If the search misses it, open the series yourself on the other site and
use **Move a tracked title here**. **Sites** is one list of folds: Sites (every
site, including ones that only work through the browser extension, and adult works), Timing and cache (pacing
between requests, advanced timing, the saved-pages cache with "Clear cache…", developer options), Network
(proxy, which is the only proxy Sources uses: the Windows or environment proxy settings are ignored; and saved
page layouts per site) and Activity. Sites lists the sites that only work through the browser extension as
read-only rows marked **Extension only** (under Site web addresses): Baihe does not fetch them itself, so there
is no address to edit. **Sites allowed from away** (Network) decides which sites a comic or novel link may come
from when it is pasted on a phone or another device: only sites the app has a reader for, plus the ones you list
there (one per line; subdomains count). At the PC any public site still works. A refused link says where to add
the site (Site check and Identify media read follow the same rule). Every import from away, and every refused
one, adds a line to the bell for the PC owner and admins; it is pushed to Discord or ntfy only when "This channel
is only mine" is on. Comic imports (and extension pages) skip images from known ad networks, banner-shaped
images and page-sized images inside ad, sidebar or related-series boxes.

**Saved manga** (in Library tools) lists the chapters saved as CBZ files and opens them in a built-in reader
that has the same **Double page** and **First page alone** settings as the comic reader, saved per series in
this browser; the files also work in any comic reader.

### When a source or a lookup fails

A Sources action that fails says why: the site is limiting requests (try again in a few minutes), took too
long, could not be reached, refused this connection, needs a sign-in or purchase, or changed its pages so the
adapter can't read them. In a chapter import or save a chapter whose page can't be read fails on its own and
the rest go on; a comic chapter with no pages is reported, not counted as imported. Test now on a paused
source says how long the pause has left and keeps the last result. "Will this site work?" no longer says a
built-in adapter supports a page it could not load. Research online names Gemini's reason too: the key's
request limit is used up, the key was refused, Gemini is down, a safety filter withheld the answer, or the
answer was cut off; when Google refused the request before searching, no search is counted. Research online
uses Gemini 3.5 Flash-Lite or 3.8 Flash (Google is retiring 2.5 on 1 December) and needs a paid Gemini key,
because Google gives free-tier keys no Google Search on these models; a free-tier key is told so before
anything is asked. Google gives a paid key 5,000 free searches a month, then about $0.014 each. When Google
says a model's free requests for today are used up, Research online stops using that model until the next day
and asks you to pick the other one. "Create + fill with AI" (metadata autofill) now uses Gemini, so a Gemini
key is enough.

### Metadata romanization

Credits keep the original script and gain a romanized companion: 一半山川 displays as "Yiban Shanchuan (一半山川)".
Personal names are romanized; studios and platforms use their established English name where one exists (晋江文学城
as "JJWXC").

### Fetching from JS-heavy sites

Some sites (baihehub, Fanjiao) build pages with JavaScript, so a plain fetch returns an empty shell.
`page_fetch.py` handles it in three layers: it detects an unrendered shell and says so; with the `playwright`
package installed (Diagnostics > Packages and installs > Packages, or `pip install playwright`) it re-fetches
with a real browser: an installed Chrome or Edge, Playwright's own Chromium, or the program named by the
`BAIHE_BROWSER_PATH` system environment variable. No browser download is needed when Chrome or Edge is
installed; Diagnostics > Setup shows the package and the browser separately (the browser install sits above it
in Setup); and manual paste (copy the page text into the app) always works.
