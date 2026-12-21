"""Structured (non-LLM) extractors, exercised with hand-built synthetic
fixtures matching each source's real shape. These guard against a refactor
quietly breaking a parser; when a live site changes format, add a saved fixture
of its new HTML/JSON here and assert the expected parse.

The synthetic inputs are intentionally minimal — enough fields for the parser
to succeed — since the goal is to lock in field-mapping and drop/skip rules,
not to reproduce a whole page."""
import json

from freezegun import freeze_time

import scraper_core as sc


def test_jsonld_events_basic():
    html = """
    <html><head>
    <script type="application/ld+json">
    {"@type": "Event", "name": "Hayden &amp; Friends",
     "startDate": "2026-10-02T19:00:00-04:00", "endDate": "2026-10-02T22:00:00-04:00",
     "url": "https://therockwell.org/e/hayden",
     "description": "<p>An evening of folk.</p>",
     "image": ["https://cdn/img.jpg"],
     "offers": {"price": "23", "url": "https://tix"}}
    </script></head></html>
    """
    events = sc.extract_jsonld_events(html, "https://therockwell.org")
    assert len(events) == 1
    e = events[0]
    assert e["title"] == "Hayden & Friends"           # HTML entity unescaped
    assert e["start"] == "2026-10-02T19:00"
    assert e["description"] == "An evening of folk."    # tags stripped
    assert e["image_url"] == "https://cdn/img.jpg"      # first of the list
    assert e["cost"] == "$23"


def test_jsonld_dedups_repeated_event():
    one = ('{"@type":"Event","name":"X","startDate":"2026-10-02T19:00:00",'
           '"url":"u"}')
    html = f'<script type="application/ld+json">[{one},{one}]</script>'
    assert len(sc.extract_jsonld_events(html, "https://x.org")) == 1


def test_jsonld_fix_tz_offset_recovers_local_walltime():
    # The West End Museum's The Events Calendar install stamps local wall-clock
    # digits with an offset such that the true local time is the instant's UTC
    # wall clock: '07:00-04:00' is really 11:00 AM, '14:00-04:00' is 6:00 PM.
    html = """
    <script type="application/ld+json">
    {"@type":"Event","name":"Walking Tour",
     "startDate":"2026-07-23T07:00:00-04:00","endDate":"2026-07-23T08:30:00-04:00",
     "url":"https://www.eventbrite.com/e/abc"}
    </script>
    """
    # default (Rockwell): trust the digits verbatim
    assert sc.extract_jsonld_events(html, "https://x.org")[0]["start"] == "2026-07-23T07:00"
    # corrected (WEM): shift to the true local time
    fixed = sc.extract_jsonld_events(html, "https://x.org", fix_tz_offset=True)[0]
    assert fixed["start"] == "2026-07-23T11:00"
    assert fixed["end"] == "2026-07-23T12:30"


def test_jsonld_fix_tz_offset_est_and_midnight_rollover():
    # DST-safe: an EST (-05:00) label shifts by 5h, and a late event can roll
    # to the next calendar day without string surgery.
    html = """
    <script type="application/ld+json">
    {"@type":"Event","name":"Late Talk",
     "startDate":"2026-01-15T20:00:00-05:00","url":"u"}
    </script>
    """
    assert sc.extract_jsonld_events(html, "https://x.org", fix_tz_offset=True)[0]["start"] == "2026-01-16T01:00"


def test_squarespace_events_basic():
    # startDate is epoch-ms UTC; 2026-06-15T00:00Z -> 2026-06-14T20:00 EDT.
    doc = {"upcoming": [{
        "title": "Jazz Trio",
        "startDate": 1781827200000,
        "fullUrl": "/events/jazz",
        "body": "<p>Late set.</p>",
        "assetUrl": "https://images.squarespace-cdn.com/x.jpg",
    }]}
    events = sc.extract_squarespace_events(json.dumps(doc), "https://lilypadinman.com")
    assert len(events) == 1
    assert events[0]["title"] == "Jazz Trio"
    assert events[0]["start"].startswith("2026-06-1")
    assert events[0]["image_url"] == "https://images.squarespace-cdn.com/x.jpg"
    assert events[0]["source_url"] == "https://lilypadinman.com/events/jazz"


def test_aeg_events_basic():
    # Minimal .entry.sinclair block matching The Sinclair's AEG/AXS template.
    html = """
    <div class="entry sinclair clearfix">
      <div class="thumb">
        <a href="https://www.sinclaircambridge.com/events/detail/1317869">
          <img src="https://images.axs.com/buck-meek.jpg"/></a>
      </div>
      <div class="info">
        <div class="title">
          <h5 class="presentedBy"></h5>
          <h3 class="carousel_item_title_small">
            <a href="https://www.sinclaircambridge.com/events/detail/1317869">Buck Meek</a></h3>
          <h4 class="supporting">Kisser</h4>
        </div>
        <div class="date-time-container">
          <span class="date"><span class="fa fa-calendar-o"></span>Wed, Jul 8, 2026</span>
          <span class="time"><span class="fa fa-clock-o"></span>Doors&#9;7:00 PM</span>
          <span class="age">All Ages</span>
        </div>
      </div>
      <div class="buttons">
        <a class="btn-tickets tickets status_1" href="https://www.axs.com/events/1317869/buck-meek">Buy Tickets</a>
      </div>
    </div>
    """
    events = sc.extract_aeg_events(html, "https://www.sinclaircambridge.com")
    assert len(events) == 1
    e = events[0]
    # Deterministic headliner only — NOT merged with the support act. This is the
    # whole point: the LLM used to jitter between "Buck Meek" and "Buck Meek -
    # Kisser", churning the title-derived id.
    assert e["title"] == "Buck Meek"
    assert e["start"] == "2026-07-08T19:00:00"
    assert e["description"] == "Kisser"
    assert e["image_url"] == "https://images.axs.com/buck-meek.jpg"
    assert e["ticket_url"] == "https://www.axs.com/events/1317869/buck-meek"
    # Stable per-event permalink drives the id (survives title/time edits).
    assert e["source_url"] == "https://www.sinclaircambridge.com/events/detail/1317869"


def test_events_manager_basic_and_dedup():
    # Two .em-event blocks for the SAME event (the plugin renders each event in
    # multiple layouts) plus one distinct event. Expect 2 events, not 3.
    block = """
    <div class="em-event em-item" data-href="https://artsatthearmory.org/events/widowspeak/">
      <div class="em-item-image"><div class="em-item-image-wrapper">
        <img src="https://artsatthearmory.org/wp/widowspeak.webp"/></div></div>
      <div class="em-item-info">
        <h3 class="em-item-title"><a href="https://artsatthearmory.org/events/widowspeak/">Widowspeak with Neu Blume</a></h3>
        <div class="em-event-meta em-item-meta">
          <div class="em-item-meta-line em-event-date em-event-meta-datetime"><span class="em-icon"></span>Fri. Jul. 03, 2026</div>
          <div class="em-item-meta-line em-event-time em-event-meta-datetime"><span class="em-icon"></span>7:00 pm - 10:00 pm</div>
        </div>
      </div>
    </div>"""
    other = block.replace("widowspeak", "swing").replace("Widowspeak with Neu Blume", "West Coast Swing").replace("Jul. 03", "Jul. 06")
    html = f"<div class='em-list'>{block}{block}</div><div class='em-grid'>{other}</div>"
    events = sc.extract_events_manager(html, "https://artsatthearmory.org")
    assert len(events) == 2                       # the duplicate render collapsed
    e = next(x for x in events if "Widowspeak" in x["title"])
    assert e["title"] == "Widowspeak with Neu Blume"
    assert e["start"] == "2026-07-03T19:00:00"
    assert e["end"] == "2026-07-03T22:00:00"      # both start and end parsed
    assert e["image_url"] == "https://artsatthearmory.org/wp/widowspeak.webp"
    assert e["source_url"] == "https://artsatthearmory.org/events/widowspeak/"


def test_crystal_events_basic():
    html = """
    <article class="grid-item event-grid-item post-3304 event">
      <div class="event-grid-header">
        <img class="wp-post-image" data-src="https://www.crystalballroomboston.com/wp/gash.jpg"/>
      </div>
      <h2 class="entry-title">GASH – Villain’s Ball</h2>
      <div class="entry-footer">
        <div class="event-meta">Sat, Jul 11, 2026 Show 8:00 pm Doors 7:00 pm 21+</div>
        <a class="event-link" href="https://www.crystalballroomboston.com/events/gash-villains-ball/">Details</a>
        <a href="https://www.ticketmaster.com/event/010064C1E0E4DF5D">Purchase Tickets</a>
      </div>
    </article>
    """
    events = sc.extract_crystal_events(html, "https://www.crystalballroomboston.com")
    assert len(events) == 1
    e = events[0]
    assert e["title"] == "GASH – Villain’s Ball"
    assert e["start"] == "2026-07-11T20:00:00"     # Show time, not Doors
    assert e["source_url"] == "https://www.crystalballroomboston.com/events/gash-villains-ball/"
    assert "ticketmaster" in e["ticket_url"]
    assert e["image_url"] == "https://www.crystalballroomboston.com/wp/gash.jpg"


# Sally's calendar carries no year, so parse_sally_datetime infers one from the
# current date — freeze it, or this fixture's July dates roll to next year once
# the real clock passes them and the asserted 2026 stamps start failing.
@freeze_time("2026-07-01")
def test_sally_events_multi_show_section_and_prices():
    # A section with two shows joined by "followed by ...", plus a "* * *" one.
    html = """
    <section>Sunday July 5 500pm Cambridge-Somerville All-Stars Free show ! followed by ... Sunday July 5 930pm Dub Apocalypse No cover !!</section>
    <section>Saturday July 4 730pm * * * Stan Martin Band $10</section>
    <section>Wednesday July 1 730pm Fandango! with Chris Cote No cover !!</section>
    <section>16</section>
    """
    events = sc.extract_sally_events(html, "https://www.sallyobriensbar.com")
    by = {e["title"]: e for e in events}
    assert len(events) == 4                                  # stray "16" skipped
    assert by["Cambridge-Somerville All-Stars"]["start"] == "2026-07-05T17:00:00"
    assert by["Cambridge-Somerville All-Stars"]["cost"] == "Free"
    assert by["Dub Apocalypse"]["start"] == "2026-07-05T21:30:00"   # second show split out
    assert by["Stan Martin Band"]["cost"] == "$10"          # "* * *" separator stripped
    assert by["Fandango! with Chris Cote"]["cost"] == "Free"  # trailing "!" in act kept


def test_aeg_datetime_parses_explicit_year():
    assert sc.parse_aeg_datetime("Tue, Jul 7, 2026", "Doors 7:00 PM") == "2026-07-07T19:00:00"
    # Full month name and no weekday still parse.
    assert sc.parse_aeg_datetime("July 7, 2026", "8:30 PM") == "2026-07-07T20:30:00"
    # Unparseable time falls back to midnight (event still lands on the day).
    assert sc.parse_aeg_datetime("Tue, Jul 7, 2026", "time TBA") == "2026-07-07T00:00:00"
    assert sc.parse_aeg_datetime("no date here", "7:00 PM") is None


def test_squarespace_drops_placeholder_image():
    doc = {"upcoming": [{
        "title": "No Art Show", "startDate": 1781827200000,
        "assetUrl": "https://static1.squarespace.com/static/placeholder.png",
    }]}
    events = sc.extract_squarespace_events(json.dumps(doc), "https://x.com")
    assert events[0]["image_url"] is None


def test_aeronaut_filters_and_maps_category():
    feed = [
        {"venue_slug": "somerville", "category": "Music", "name": "Band A",
         "date": "2026-07-04", "start": "20:00:00"},
        {"venue_slug": "somerville", "category": "Closed", "name": "Holiday",
         "date": "2026-07-04", "start": "00:00:00"},          # dropped
        {"venue_slug": "allston", "category": "Music", "name": "Elsewhere",
         "date": "2026-07-04", "start": "20:00:00"},          # wrong venue
        {"venue_slug": "somerville", "category": "Bike", "name": "Group Ride",
         "date": "2026-07-05", "start": "10:00:00"},
    ]
    events = sc.extract_aeronaut_events(json.dumps(feed), "https://aeronaut")
    titles = {e["title"]: e["category"] for e in events}
    assert titles == {"Band A": "music", "Group Ride": "community"}


def test_aeronaut_bad_json_returns_empty():
    assert sc.extract_aeronaut_events("not json", "https://x") == []


def _mos_card(title, href, date_text, img_src="/sites/default/files/x.jpg",
              summary="A night of science and sound..."):
    return {"event_listing": f"""
        <div class="listing-item">
          <a href="{href}" class="listing-item__image"><img src="{img_src}" /></a>
          <div class="listing-item__date"><div class="field__item">{date_text}</div></div>
          <h3 class="listing-item__title"><a href="{href}">{title}</a></h3>
          <div class="listing-item__summary">{summary}</div>
        </div>"""}


@freeze_time("2026-07-25")
def test_mos_subspace_events_basic():
    data = {"results": [
        _mos_card("Blue Light Bandits", "/events/blue-light-bandits",
                  "Thursday, August 6 | 7:30 pm"),
    ]}
    events = sc.extract_mos_subspace_events(json.dumps(data), "https://www.mos.org")
    assert len(events) == 1
    e = events[0]
    assert e["title"] == "Blue Light Bandits"
    assert e["start"] == "2026-08-06T19:30:00"
    assert e["source_url"] == "https://www.mos.org/events/blue-light-bandits"
    assert e["image_url"] == "https://www.mos.org/sites/default/files/x.jpg"
    assert e["description"] == "A night of science and sound..."


@freeze_time("2026-07-25")
def test_mos_subspace_events_handles_pm_period_and_doors_show_split():
    data = {"results": [
        _mos_card("Facing the Falls", "/events/facing-falls",
                  "Wednesday, July 29 | 7:00 p.m."),
        # "Doors at X, Show at Y" — first (doors) time wins, matching the
        # first-match convention used elsewhere (parse_aeg_datetime).
        _mos_card("Shine the Light", "/events/shine-the-light",
                  "Friday, August 21 | Doors at 6:30 pm, Show at 7:00 pm"),
    ]}
    events = sc.extract_mos_subspace_events(json.dumps(data), "https://www.mos.org")
    by = {e["title"]: e["start"] for e in events}
    assert by["Facing the Falls"] == "2026-07-29T19:00:00"
    assert by["Shine the Light"] == "2026-08-21T18:30:00"


@freeze_time("2026-12-15")
def test_mos_subspace_events_rolls_year_forward_for_january():
    # A January listing seen in December should be inferred as next year.
    data = {"results": [
        _mos_card("New Year Show", "/events/new-year-show",
                  "Friday, January 9 | 7:00pm"),
    ]}
    events = sc.extract_mos_subspace_events(json.dumps(data), "https://www.mos.org")
    assert events[0]["start"] == "2027-01-09T19:00:00"


def test_mos_subspace_events_bad_json_returns_empty():
    assert sc.extract_mos_subspace_events("not json", "https://x") == []


# --- mos.org's second date format: "Month D-D, YYYY at H:MM pm", no "|" ---

@freeze_time("2026-12-21")
def test_mos_date_times_parses_range_with_explicit_year():
    """The format that silently broke the scraper in Dec 2026: an en-dash day
    range, an explicit year, 'at' instead of '|', and two semicolon-joined
    segments — one of which lists two showings on the same day."""
    out = sc.parse_mos_date_times(
        "February 25–26, 2027 at 8:00 pm; February 27, 2027 at 2:00 pm and 8:00 pm")
    assert out == [
        "2027-02-25T20:00:00",
        "2027-02-26T20:00:00",
        "2027-02-27T14:00:00",   # matinee and evening are separate showings
        "2027-02-27T20:00:00",
    ]


@freeze_time("2026-12-21")
def test_mos_date_times_explicit_year_is_not_rolled_forward():
    # An explicit past year is authoritative — only year-less dates get inferred.
    assert sc.parse_mos_date_times("March 3, 2026 at 7:00 pm") == ["2026-03-03T19:00:00"]


@freeze_time("2026-07-25")
def test_mos_date_times_still_reads_the_older_pipe_format():
    # Regression guard: the original "Weekday, Month D | H:MM pm" cards.
    assert sc.parse_mos_date_times("Thursday, August 6 | 7:30 pm") == ["2026-08-06T19:30:00"]
    # "Doors/Show" collapses to one showing, unlike a plain "and" time list.
    assert sc.parse_mos_date_times(
        "Friday, August 21 | Doors at 6:30 pm, Show at 7:00 pm") == ["2026-08-21T18:30:00"]


@freeze_time("2026-12-21")
def test_mos_date_times_returns_empty_on_junk():
    assert sc.parse_mos_date_times("Dates to be announced") == []
    assert sc.parse_mos_date_times("") == []
    assert sc.parse_mos_date_times(None) == []


@freeze_time("2026-12-21")
def test_mos_subspace_card_with_range_yields_one_event_per_night():
    """A multi-night run must appear on every night — the app is a 'tonight'
    feed, so collapsing it to the first date hides it for the rest of the run."""
    data = {"results": [
        _mos_card("Huang Yi & KUKA", "/events/huang-yi-kuka",
                  "February 25–26, 2027 at 8:00 pm"),
    ]}
    events = sc.extract_mos_subspace_events(json.dumps(data), "https://www.mos.org")
    assert [e["start"] for e in events] == ["2027-02-25T20:00:00", "2027-02-26T20:00:00"]
    # Same show, so the shared title/permalink repeat; the start is what differs.
    assert {e["title"] for e in events} == {"Huang Yi & KUKA"}
    assert {e["source_url"] for e in events} == {"https://www.mos.org/events/huang-yi-kuka"}


def test_dice_events_basic():
    # Minimal DICE api/v2 shape: UTC instant + type tag + per-event permalink.
    feed = {"data": [{
        "name": "Wicked 80&#39;s ft. DJ Panda",
        "date": "2026-07-02T23:00:00Z",          # -> 19:00 EDT
        "date_end": "2026-07-03T03:00:00Z",
        "status": "on-sale",
        "type_tags": ["music:dj"],
        "url": "https://link.dice.fm/abc123",
        "raw_description": "A night of new wave.",
        "event_images": {"landscape": "https://dice-media/land.jpg",
                          "portrait": "https://dice-media/port.jpg"},
    }]}
    events = sc.extract_dice_events(json.dumps(feed), "https://dice")
    assert len(events) == 1
    e = events[0]
    assert e["title"] == "Wicked 80's ft. DJ Panda"     # HTML entity unescaped
    assert e["start"] == "2026-07-02T19:00"             # UTC Z -> naive EDT
    assert e["end"] == "2026-07-02T23:00"
    assert e["category"] == "music"                     # type tag prefix
    assert e["image_url"] == "https://dice-media/land.jpg"   # landscape preferred
    assert e["source_url"] == e["ticket_url"] == "https://link.dice.fm/abc123"


def test_dice_drops_cancelled_and_defaults_category():
    feed = {"data": [
        {"name": "Cancelled Show", "date": "2026-07-10T23:00:00Z",
         "status": "cancelled", "type_tags": ["music:live"]},   # dropped
        {"name": "Untagged Show", "date": "2026-07-11T23:00:00Z",
         "status": "on-sale"},                                  # default category
    ]}
    events = sc.extract_dice_events(json.dumps(feed), "https://dice")
    titles = {e["title"]: e["category"] for e in events}
    assert titles == {"Untagged Show": "music"}                 # music venue default


def test_dice_bad_json_returns_empty():
    assert sc.extract_dice_events("not json", "https://x") == []


@freeze_time("2026-07-17")
def test_tablelist_events_basic():
    # Minimal Tablelist /v1/venues/<id>/events shape: UTC instants carrying the
    # real local door/close time, a marquee `date` we ignore, and seoPathname.
    feed = {"data": [{
        "id": "43ddeb2b863cd39d",
        "name": "Valyn &amp; Friends",
        "date": "2026-07-18T06:00:00.000Z",              # marquee "night of" — ignored
        "dateStart": "2026-07-18T02:00:00.000Z",         # -> 22:00 EDT (Jul 17)
        "dateEnd": "2026-07-18T07:00:00.000Z",           # -> 03:00 EDT (Jul 18)
        "deleted": False,
        "publish": {"tablelist": True},
        "seoPathname": "valyn-at-scorpion-bar-boston-43ddeb2b863cd39d",
        "primaryImage": {"large": "https://cdn/large.jpg",
                         "original": "https://cdn/orig.jpg"},
    }]}
    events = sc.extract_tablelist_events(json.dumps(feed), "https://api.tablelist.com")
    assert len(events) == 1
    e = events[0]
    assert e["title"] == "Valyn & Friends"               # HTML entity unescaped
    assert e["start"] == "2026-07-17T22:00"              # dateStart, not marquee date
    assert e["end"] == "2026-07-18T03:00"
    assert e["category"] == "music"                       # DJ/nightlife feed
    assert e["image_url"] == "https://cdn/large.jpg"      # large preferred
    assert (e["source_url"] == e["ticket_url"] ==
            "https://www.tablelist.com/e/valyn-at-scorpion-bar-boston-43ddeb2b863cd39d")


@freeze_time("2026-07-17")
def test_tablelist_strips_trailing_venue_name_suffix():
    # Some venues (The Grand Boston) suffix the act with "| <venueName>"; the
    # extractor strips a trailing "| <venueName>" (or "- <venueName>") so the
    # card shows just the act. Feeds without a suffix (Scorpion) are untouched.
    feed = {"data": [
        {"name": "Avello | The Grand Boston", "venueName": "The Grand Boston",
         "dateStart": "2026-07-25T02:00:00.000Z", "publish": {"tablelist": True}},
        {"name": "Certified", "venueName": "Scorpion Bar Boston",
         "dateStart": "2026-07-25T02:00:00.000Z", "publish": {"tablelist": True}},
    ]}
    events = sc.extract_tablelist_events(json.dumps(feed), "https://api.tablelist.com")
    assert [e["title"] for e in events] == ["Avello", "Certified"]


@freeze_time("2026-07-17")
def test_tablelist_drops_past_deleted_unpublished_and_bad_end():
    feed = {"data": [
        # Well before the 36h active window -> dropped.
        {"name": "Old Night", "dateStart": "2026-07-01T02:00:00.000Z",
         "publish": {"tablelist": True}},
        # Soft-deleted -> dropped.
        {"name": "Deleted", "dateStart": "2026-07-25T02:00:00.000Z",
         "deleted": True, "publish": {"tablelist": True}},
        # Not published to Tablelist -> dropped.
        {"name": "Hidden", "dateStart": "2026-07-25T02:00:00.000Z",
         "publish": {"tablelist": False}},
        # Kept, but dateEnd not after start -> end is None, not a backwards range.
        {"name": "No End", "dateStart": "2026-07-25T02:00:00.000Z",
         "dateEnd": "2026-07-25T02:00:00.000Z", "publish": {"tablelist": True}},
    ]}
    events = sc.extract_tablelist_events(json.dumps(feed), "https://api.tablelist.com")
    assert [e["title"] for e in events] == ["No End"]
    assert events[0]["end"] is None


def test_tablelist_bad_json_returns_empty():
    assert sc.extract_tablelist_events("not json", "https://x") == []


# --- Google Calendar ICS (Village Social) ------------------------------------

# CRLF line endings + a folded DESCRIPTION line (leading space continues it),
# a timed UTC show, an all-day annotation, and a plain-text description.
_ICS = (
    "BEGIN:VCALENDAR\r\n"
    "VERSION:2.0\r\n"
    "BEGIN:VEVENT\r\n"
    "DTSTART:20260719T000000Z\r\n"          # midnight UTC Jul 19 = 8pm EDT Jul 18
    "DTEND:20260719T020000Z\r\n"
    "SUMMARY:Peter Janson\r\n"
    "DESCRIPTION:<div dir=\"auto\">Solo jazz\r\n"
    "  guitarist</div>\r\n"                  # folded continuation + HTML
    "URL:https://example.com/janson\r\n"
    "END:VEVENT\r\n"
    "BEGIN:VEVENT\r\n"
    "DTSTART;VALUE=DATE:20260717\r\n"        # all-day annotation — skipped
    "DTEND;VALUE=DATE:20260718\r\n"
    "SUMMARY:Private Event\r\n"
    "END:VEVENT\r\n"
    "BEGIN:VEVENT\r\n"
    "DTSTART:20261114T010000Z\r\n"           # Nov = EST (-5): 1am UTC = 8pm EST Nov 13
    "SUMMARY:Eva James\r\n"
    "DESCRIPTION:no html here\r\n"           # bare text, no BeautifulSoup needed
    "END:VEVENT\r\n"
    "END:VCALENDAR\r\n"
)


# --- accesso ShoWare performance list (McCarthy's, tickets.24hourmusic.com) ---

SHOWARE_BASE = "https://tickets.24hourmusic.com"


def _showare_perf(**over):
    """A minimal performancelist.asp row — only the fields the parser reads."""
    perf = {
        "EventID": 1670,
        "PerformanceID": 3639,
        "Event": "The Forest Effect Upstairs at McCarthy's",
        "PerformanceName": "Boston-based The Forest Effect plays original rock",
        "PerformanceDateTime": "Sunday, January 31, 2027 3:00:00 PM",
        "PerformanceEndDateTime": "Sunday, January 31, 2027 5:00:00 PM",
        "Description": "<p>An&nbsp;evening of <strong>rock</strong></p>",
        "Venue": "McCarthy's",
        "PerformanceImage": "foresteffectsw27.jpg",
        "Image1": "foresteffectsw27.jpg",
        "PerformanceMinPrice": 19.95,
        "PerformanceMaxPrice": 19.95,
        "isPackage": 0,
    }
    perf.update(over)
    return perf


@freeze_time("2026-12-21")
def test_showare_events_basic():
    feed = {"performance": [_showare_perf()], "perfCount": 1}
    events = sc.extract_showare_events(json.dumps(feed), SHOWARE_BASE)
    assert len(events) == 1
    e = events[0]
    # Title drops the trailing "<room> at <Venue>" (the card shows the venue)...
    assert e["title"] == "The Forest Effect"
    # ...but `location` keeps it, so location_keywords routes it to the
    # mccarthys-upstairs sub-venue.
    assert e["location"] == "The Forest Effect Upstairs at McCarthy's"
    assert e["start"] == "2027-01-31T15:00"      # already venue-local wall time
    assert e["end"] == "2027-01-31T17:00"
    assert e["cost"] == "$19.95"
    assert e["image_url"] == f"{SHOWARE_BASE}/UPLImage/foresteffectsw27.jpg"
    # PerformanceID (unique per showing), not EventID (shared across a series).
    assert e["source_url"] == e["ticket_url"] == f"{SHOWARE_BASE}/ordertickets.asp?p=3639"
    # PerformanceName leads the description; feed HTML is flattened to text.
    assert e["description"] == (
        "Boston-based The Forest Effect plays original rock. An evening of rock")


@freeze_time("2026-12-21")
def test_showare_events_drops_past_and_packages():
    feed = {"performance": [
        _showare_perf(PerformanceDateTime="Sunday, November 29, 2026 3:00:00 PM"),
        _showare_perf(isPackage=1),                       # multi-event ticket product
        _showare_perf(PerformanceDateTime="bad date"),
        _showare_perf(Event="", PerformanceName="no event name"),
        _showare_perf(PerformanceDateTime="Sunday, January 31, 2027 3:00:00 PM"),
    ], "perfCount": 5}
    events = sc.extract_showare_events(json.dumps(feed), SHOWARE_BASE)
    assert [e["start"] for e in events] == ["2027-01-31T15:00"]


@freeze_time("2026-12-21")
def test_showare_events_price_and_image_edge_cases():
    feed = {"performance": [
        _showare_perf(PerformanceMinPrice=20.0, PerformanceMaxPrice=20.0),
        _showare_perf(PerformanceMinPrice=15.0, PerformanceMaxPrice=35.5),
        _showare_perf(PerformanceMinPrice=0, PerformanceMaxPrice=0),
        _showare_perf(PerformanceImage="blank.gif", Image1="blank.gif"),
    ], "perfCount": 4}
    events = sc.extract_showare_events(json.dumps(feed), SHOWARE_BASE)
    assert [e["cost"] for e in events] == ["$20", "$15–$35.50", "Free", "$19.95"]
    assert events[3]["image_url"] is None     # blank.gif is ShoWare's placeholder


@freeze_time("2026-12-21")
def test_showare_events_keeps_venue_name_inside_an_act_name():
    # Only a *trailing* "at <Venue>" is stripped, so a venue name that's part of
    # the act survives.
    feed = {"performance": [_showare_perf(Event="The McCarthy's Family Band")], "perfCount": 1}
    events = sc.extract_showare_events(json.dumps(feed), SHOWARE_BASE)
    assert events[0]["title"] == "The McCarthy's Family Band"


def test_showare_events_bad_json_returns_empty():
    assert sc.extract_showare_events("not json", SHOWARE_BASE) == []


def test_parse_showare_datetime_formats():
    assert sc.parse_showare_datetime("Sunday, January 3, 2027 3:00:00 PM") == "2027-01-03T15:00"
    assert sc.parse_showare_datetime("January 3, 2027 3:00 PM") == "2027-01-03T15:00"
    assert sc.parse_showare_datetime("Sunday, January 3, 2027") == "2027-01-03T00:00"
    assert sc.parse_showare_datetime("") is None
    assert sc.parse_showare_datetime("next Tuesday") is None


def test_gcal_ics_converts_utc_skips_allday_and_unfolds():
    events = sc.extract_gcal_ics(_ICS, "https://x")
    by = {e["title"]: e for e in events}
    assert set(by) == {"Peter Janson", "Eva James"}      # all-day marker skipped
    # UTC → Eastern (EDT in July), and folded/HTML description flattened.
    j = by["Peter Janson"]
    assert j["start"] == "2026-07-18T20:00:00"
    assert j["end"] == "2026-07-18T22:00:00"
    assert j["description"] == "Solo jazz guitarist"
    assert j["source_url"] == "https://example.com/janson"
    # DST handled by zoneinfo: November is EST (-5), not the summer -4.
    assert by["Eva James"]["start"] == "2026-11-13T20:00:00"
    assert by["Eva James"]["description"] == "no html here"


def test_gcal_ics_empty_feed_returns_empty():
    assert sc.extract_gcal_ics("BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n", "https://x") == []


def _neom_cal(*, year=2026, months):
    # months: list of (name, [(day, status), ...]) with status in
    # "open"/"special"/"closed", matching Boston Open Market's real markup.
    month_html = ""
    for name, days in months:
        day_html = "".join(
            f'<div class="vbom-cal-day vbom-cal-{status}">{day}</div>'
            for day, status in days
        )
        month_html += (
            f'<div class="vbom-cal-month">'
            f'<div class="vbom-cal-month-name">{name}</div>'
            f'<div class="vbom-cal-saturdays">{day_html}</div></div>'
        )
    return f"""
    <p>{year} Season at a Glance</p>
    <div class="vbom-cal-months">{month_html}</div>
    """


def test_neom_boston_calendar_skips_closed_and_flags_special():
    html = _neom_cal(months=[
        ("May", [(2, "open"), (9, "special"), (16, "closed")]),
    ])
    events = sc.extract_neom_boston_calendar(html, "https://neom.example/boston")
    starts = {e["start"]: e for e in events}
    assert set(starts) == {"2026-05-02T12:00:00", "2026-05-09T12:00:00"}
    assert starts["2026-05-02T12:00:00"]["title"] == "Boston Open Market"
    assert starts["2026-05-09T12:00:00"]["title"] == "Boston Open Market — Specialty Market"
    assert all(e["end"].endswith("17:00:00") for e in events)
    assert all(e["category"] == "market" for e in events)


def test_neom_boston_calendar_reads_year_from_season_label():
    html = _neom_cal(year=2027, months=[("June", [(5, "open")])])
    events = sc.extract_neom_boston_calendar(html, "https://neom.example/boston")
    assert events[0]["start"] == "2027-06-05T12:00:00"


def test_neom_boston_calendar_missing_grid_returns_empty():
    assert sc.extract_neom_boston_calendar("<p>redesigned page</p>", "https://neom.example/boston") == []
