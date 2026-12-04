# Vinyl Finder

Find forgotten favourites in your Last.fm history and match them to vinyl on Discogs.

It reads your full scrobble history and looks for **sustained** interest, not one-off listens:

- **Most of the album (the main rule):** 50%+ of the album's tracks played 10+ times each, over 3+ different months (albums of 5+ tracks).
- **A single track you really love:** 60+ plays of one track over 6+ different months lists its record on its own,
  in a separate **Singles** tab. It also ranks albums that pass the main rule higher.
- **Forgotten boost:** ranked higher if your busiest year with it was 3+ years ago and you've barely played it in the last 12 months.
- **Clearly loved:** 80%+ of tracks played 10+ times (or 150+ total plays) → suggests a special pressing.

Only plays inside the time window (default: last 10 years) count. Every number above is editable in the **Rules** tab.

Each candidate shows the album's tracklist in order, with a bar per track for how often you played it.
Next to it, a listening-history chart shows plays per month, quarter or year (depending on how long the
album has been in your history), so you can see when you loved it and when it went quiet.
Candidates are matched on Discogs, showing vinyl pressings with current lowest price and copies for sale. You pick
which ones to add to your Discogs wantlist. Albums already in your Discogs collection are hidden. The **Want list** tab
lets you star a handful (default 5) as your *priority* list: the records you're actively hunting for.

The **Japan** tab checks every album on your Discogs wantlist for Japanese vinyl pressings. Where one exists and you
don't already want or own a Japanese pressing, it shows them with prices. You can add the Japanese pressing next to
the one you want, or replace it. A replaced record's place on your priority list moves to the Japanese pressing.

## Running it

You need Python 3.10 or newer ([python.org/downloads](https://www.python.org/downloads/); on Windows tick *"Add python.exe to PATH"*).

```bash
git clone https://github.com/cliffhazell/vinyl-finder.git
cd vinyl-finder
python -m venv .venv
# macOS / Linux:
source .venv/bin/activate
# Windows (PowerShell):
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python run.py
```

Your browser opens at <http://127.0.0.1:8000>. If Safari refuses it with an "HTTPS-Only" error, open that address in Chrome or Firefox instead. Next time, just activate the venv and run `python run.py`.

**Try it first without any accounts:** `python run.py --demo` loads made-up listening history into a separate
database (`data-demo/`).

### First-time setup (in the app's Setup tab)

1. **Last.fm API key:** create one at <https://www.last.fm/api/account/create> (any name; callback URL can be blank).
2. **Discogs token:** generate a personal access token at <https://www.discogs.com/settings/developers>.
3. Click **Sync Last.fm**. The first sync downloads your whole history at about 1,000 plays every few seconds, so a big
   library takes a few minutes. It can be stopped and resumed. Later syncs only fetch new plays.
4. Click **Sync Discogs** to load your collection and wantlist.
5. On **Candidates**, click **Find top 20 on Discogs** (or *Find on Discogs* on a single album), pick pressings, tick
   the ones you want and click **Add to Discogs wantlist**.

Keys and data are stored only on your computer, in the `data/` folder (git-ignored).

## How versions are merged

Spotify, and therefore Last.fm, names the same song differently depending on which release it was played from. These are
merged into one track:

- `Song`, `Song - 2011 Remaster`, `Song (Deluxe Edition)`, `Song - Bonus Track`, `Song (feat. X)`
- album names like `Album (Deluxe Edition)`, `Album [2021 Remaster]`, `Album (Expanded Edition)`

These are **kept separate**, because they're different recordings: remixes, live versions, demos, acoustic versions,
edits, alternate takes, mono/stereo mixes, instrumentals, single versions.

Each song is then counted under the album it was most often played from. Studio albums win over compilations, so
greatest-hits plays count toward the original album. The **Merges** tab shows everything that was grouped, with a
**Separate** button for anything merged wrongly.

To judge "most of the album", the app looks up the real tracklist on Last.fm. If none is found, it uses the number of
distinct tracks you've played and marks the count as *estimated*.

## Pressing suggestions

- **Default:** among the three most recent vinyl pressings currently for sale, the cheapest.
- **Albums you clearly love:** the most special pressing for sale (limited, coloured, deluxe, half-speed, 45 RPM,
  180 g…), cheapest on a tie.
- Promos, test pressings and unofficial releases are never suggested.

You can choose any other vinyl version from the dropdown.

**Prices:** the Discogs API gives the current lowest price and number for sale (in SEK by default). It does **not**
expose sales history, so each release has a *Sales history* link to its page on discogs.com. Discogs allows 60 API
requests a minute, so matching takes a few seconds per album. Clicking *Find on Discogs* on more albums while one is running adds
them to a queue; progress stays visible at the top of the page. Prices are cached for 24 hours.

## Development

```bash
pip install pytest
python -m pytest
```

Code layout: `vinylfinder/normalize.py` (name merging), `analysis.py` (rules), `lastfm.py` / `discogs.py`
(API clients), `service.py` (sync jobs and glue), `app.py` (web API), `static/` (UI).

Not yet supported: Spotify listening history, price alerts.
