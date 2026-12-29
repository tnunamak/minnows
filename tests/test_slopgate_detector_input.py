"""The free slopgate check, run the way a user runs it: a command over a draft."""

import json
import shutil
import subprocess
from pathlib import Path

DETECTOR = Path(__file__).resolve().parents[1] / "tools" / "slopgate" / "detector"
WEAK = "In the world of widgets, we have a game changer."


def check(tmp_path, draft, detector=DETECTOR):
    result = subprocess.run(
        ["node", str(detector / "cli.mjs"), "check", "--stdin", "--json"],
        input=draft.encode(), capture_output=True, timeout=60,
        env={"PATH": __import__("os").environ["PATH"], "HOME": str(tmp_path),
             "SLOPGATE_PATTERNS_PATH": str(tmp_path / "no-patterns.js")},
    )
    findings = json.loads(result.stdout)["findings"] if result.stdout.strip() else []
    return result.returncode, [(f["rule"], f["line"]) for f in findings]


def test_a_folder_with_spaces_accents_or_a_link_still_checks_the_draft(tmp_path):
    copy = tmp_path / "my tools é" / "detector"
    shutil.copytree(DETECTOR, copy)
    link = tmp_path / "linked"
    link.symlink_to(copy)
    for folder in (copy, link):
        code, found = check(tmp_path, WEAK, folder)
        assert code == 1
        assert ("game-changer", 1) in found


def test_a_comparison_does_not_hide_the_text_after_it(tmp_path):
    _, found = check(tmp_path, "Latency stays < 5 ms.\n" + WEAK + "\nThe queue -> empty.")
    assert ("game-changer", 2) in found


def test_html_tags_and_placeholders_are_still_left_out(tmp_path):
    markup = ('<a href="x" title="a game changer">ok</a> <br/> <session_id>\n'
              '<img\n  alt="a game changer">\n')
    assert check(tmp_path, markup) == (0, [])


def test_a_sentence_wrapped_over_two_lines_is_reported_on_its_first_line(tmp_path):
    bland = ("# Heading\n\nThe work improved the process for many people and\n"
             "produced stronger results for everyone.\n\n"
             "At 3 pm the worker wrote 12 bytes.\n")
    _, found = check(tmp_path, bland)
    assert ("bland-clean-sentence", 3) in found


def test_a_repeated_opening_is_reported_where_it_starts(tmp_path):
    repeated = "# Title\n\n" + "\n".join([
        "This tool writes the value to disk.",
        "This tool reads the value at startup.",
        "This tool counts the records each morning.",
        "At 3 pm the worker wrote 12 bytes.",
        "The next file had no records at all.",
        "A fresh run took about 10 milliseconds.",
    ])
    _, found = check(tmp_path, repeated)
    assert ("cadence-repeated-start", 3) in found


def test_front_matter_with_windows_line_ends_is_not_read_as_prose(tmp_path):
    front = "---\r\ntitle: " + WEAK + "\r\n---\r\n"
    assert check(tmp_path, front + "Short.\r\n") == (0, [])
    assert ("game-changer", 4) in check(tmp_path, front + WEAK + "\r\n")[1]


def test_one_very_long_word_does_not_leave_the_draft_unchecked(tmp_path):
    # A million characters: minutes for a search that retries from every place in the word.
    _, found = check(tmp_path, WEAK + "\n\n" + "a" * 1_000_000 + "\n")

    assert ("game-changer", 1) in found


def test_paths_are_left_out_as_before(tmp_path):
    script = """
    import { stripNonProse } from %s;
    const before = /(?:[\\p{L}\\p{M}\\p{N}_.-]+\\/)+[\\p{L}\\p{M}\\p{N}_.-]+/gu;  // the plain search, letters of every language
    const letters = ['a', 'b', '.', '/', '/', '-', '_', ' ', '\\n', 'é'];
    let seed = 7, differ = [];
    for (let run = 0; run < 20000; run++) {
      let text = '';
      for (let at = 0; at < run %% 40; at++) text += letters[(seed = (seed * 1103515245 + 12345) %% 2147483648) %% letters.length];
      const expected = text.replace(before, (m) => m.replace(/[^\\n]/g, ' '));
      if (stripNonProse(text) !== expected) differ.push(text);
    }
    console.log(JSON.stringify(differ.slice(0, 5)));
    """ % json.dumps((DETECTOR / "strip.mjs").as_uri())
    result = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=60)

    assert json.loads(result.stdout or "null") == [], result.stderr


def test_paths_with_letters_of_every_language_are_left_out(tmp_path):
    script = """
    import { stripNonProse } from %s;
    const paths = ['café/menu', 'naïve/path.js', 'cafe\u0301/menu', '日本語/パス.js', 'العربية/ملف'];
    console.log(JSON.stringify(paths.map((path) => stripNonProse('see ' + path + ' now'))));
    """ % json.dumps((DETECTOR / "strip.mjs").as_uri())
    result = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=60)

    stripped = json.loads(result.stdout or "null")
    assert stripped == ["see " + " " * len(path) + " now" for path in
                        ["café/menu", "naïve/path.js", "cafe\u0301/menu", "日本語/パス.js", "العربية/ملف"]], result.stderr
