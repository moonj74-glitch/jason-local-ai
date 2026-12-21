"""Optional real-browser check of a restore that goes wrong, and of getting the data back afterwards.

The real page, server and SQLite files, with a fake model, made-up data and faults put in on purpose. Not part of the
unittest run. Run from the source folder:
    py -3 tests\\restore_browser_check.py [folder for the screenshots]
Needs what browser_check.py needs. Exits 1 if any check fails and 2 if it could not run. Never touches the real data folder.
"""

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from browser_check import ConsoleErrors, NoBrowser, launch, open_playwright, wait_until  # noqa: E402
from local_ai.server import backup_dir  # noqa: E402
from local_ai.storage import _fingerprint  # noqa: E402
from test_safe_restore import RestoreHarness  # noqa: E402

# Everything here is allowed in a Windows folder name. "&lt;b&gt;" would turn into a tag, and "&amp;" would lose
# letters, if the page ever treated the path as HTML. "#", "%" and "'" have a meaning in SQLite's file addresses.
AWKWARD = "Jason's café & naïve notes – 日本 100%25 #1 &lt;b&gt;bold &amp; long enough to wrap"
if sys.platform != "win32":
    AWKWARD += ' <img src=x onerror="document.title=1"> "quoted"'
SHOTS = Path(sys.argv[1]) if __name__ == "__main__" and len(sys.argv) > 1 else Path(tempfile.gettempdir())


class RestoreRecoveryInTheBrowser(RestoreHarness, unittest.TestCase):
    data_folder = AWKWARD

    def check(self, name, ok, detail=""):
        self.results.append(bool(ok))
        print(f"  {'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f" - {detail}"[:600]), flush=True)

    def projects_shown(self):
        titles = self.page.locator("#projects").inner_text()
        return [title for title in ("Keep me", "Added later", "Made since") if title in titles]

    def open_list(self):
        if self.page.locator("#backup-dialog").is_visible():
            self.page.click("#close-backups")
        self.page.click("#open-backups")
        wait_until(lambda: self.page.locator("#backup-dialog").is_visible())

    def row(self, name):
        """The one row for exactly this backup: other names can start with it."""
        title = self.page.locator("strong").get_by_text(name.removesuffix(".sqlite3"), exact=True)
        return self.page.locator(".backup-row").filter(has=title)

    def restore_from_page(self, name, until):
        self.row(name).get_by_role("button", name="Restore").click()
        wait_until(lambda: until in self.page.locator("#backup-note").inner_text())
        self.page.wait_for_timeout(500)         # the page reads its projects again after the message
        return self.page.locator("#backup-note").text_content()

    def as_copied(self, selector, wanted):
        """What Jason would get by selecting the path on the page and pressing Ctrl+C."""
        return self.page.evaluate("""([selector, wanted]) => {
            const node = document.querySelector(selector).firstChild, at = node.data.indexOf(wanted);
            if (at < 0) return null;
            const range = document.createRange(); range.setStart(node, at); range.setEnd(node, at + wanted.length);
            const picked = window.getSelection(); picked.removeAllRanges(); picked.addRange(range); return picked.toString();
        }""", [selector, wanted])

    def test_everything(self):
        self.results = []
        origins = [f"http://127.0.0.1:{self.port}"]
        whole = self.backup.read_bytes()
        asked, answer, outside = [], [False], []
        with open_playwright() as pw:
            browser = launch(pw)
            self.page = page = browser.new_page(viewport={"width": 1280, "height": 900})
            errors = ConsoleErrors(page)
            page.on("request", lambda r: None if r.url.startswith("http://127.0.0.1:") else outside.append(r.url))
            page.on("dialog", lambda d: (asked.append(d.message), d.accept() if answer[0] else d.dismiss()))
            response = page.goto(origins[0] + "/")
            csp = response.headers.get("content-security-policy", "")
            wait_until(lambda: "Keep me" in self.projects_shown())
            notice, note = page.locator("#recovery-note"), page.locator("#backup-note")
            self.check("strict content security policy", "script-src 'self'" in csp and "unsafe" not in csp, csp)
            self.check("no recovery notice at the start", not notice.is_visible() and self.projects_shown() == ["Keep me", "Added later"])

            print("Saying no")
            self.open_list()
            self.row(self.name).get_by_role("button", name="Restore").click()
            page.wait_for_timeout(500)
            self.check("the question is asked, and No changes nothing",
                       len(asked) == 1 and _fingerprint(self.store.path) == self.before and self.safety() == [], str(asked))
            answer[0] = True

            print("A backup SQLite calls intact, but that has lost a column")
            self.edit("ALTER TABLE ledger DROP COLUMN body")        # after the list was drawn, so Restore can still be pressed
            said = self.restore_from_page(self.name, "nothing was changed")
            self.check("it is refused, and the reason is given", "ledger.body" in said, said)
            self.check("the data is untouched", _fingerprint(self.store.path) == self.before and self.safety() == []
                       and self.projects_shown() == ["Keep me", "Added later"])
            self.check("a refusal is not shown as a recovery", not notice.is_visible())
            self.open_list()
            self.check("the list now says so, and Restore is off", "ledger.body" in self.row(self.name).inner_text()
                       and self.row(self.name).get_by_role("button", name="Restore").is_disabled())
            self.backup.write_bytes(whole)

            print("The restore fails, and so does putting the data back")
            self.open_list()
            with self.late(), self.broken_rollback():
                said = self.restore_from_page(self.name, "RECOVERY NEEDED")
            safety = self.safety()[0]
            path = str(safety.resolve())
            self.assertIn(AWKWARD, path)
            print(f"  the path has {len(path)} characters")
            self.check("nothing claims that no change was made", "nothing was changed" not in said and "same as before" not in said, said)
            self.check("the message gives the exact path", path in said, said)
            self.check("the notice is on the page too", notice.is_visible() and path in notice.text_content(), notice.text_content())
            self.check("the path is text, not HTML", page.locator("#recovery-note *, #backup-note *, .backup-row img, .backup-row b").count() == 0
                       and page.title() == "Jason Local AI")
            copied = self.as_copied("#backup-note", path)
            self.check("copying it from the message gives the exact path", copied == path, repr(copied))
            self.check("the page shows what is really there now: the older data", self.projects_shown() == ["Keep me"]
                       and self.codes() == ["GENERAL", "KEEP"], str(self.projects_shown()))
            self.check("the named copy holds all the earlier data", _fingerprint(safety) == self.before)
            page.screenshot(path=str(SHOTS / "LAI restore recovery message.png"))

            print("Loading the page again, then closing and opening the app")
            for step in ("reload", "restart"):
                if step == "reload":
                    page.reload()
                else:
                    self.start_app()
                    origins.append(f"http://127.0.0.1:{self.port}")
                    page.goto(origins[-1] + "/")
                wait_until(lambda: "Keep me" in self.projects_shown())
                self.check(f"the notice is back after a {step}, with the exact path", notice.is_visible() and path in notice.text_content())
                copied = self.as_copied("#recovery-note", path)
                self.check("copying it from the notice gives the exact path", copied == path, repr(copied))
                self.open_list()
                self.check("it is in the backups window too", path in note.text_content())
                page.click("#close-backups")
            page.screenshot(path=str(SHOTS / "LAI restore recovery notice.png"))
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(300)
            widths = page.evaluate("[document.documentElement.scrollWidth, window.innerWidth]")
            self.check("a long path does not push a phone screen sideways", widths[0] <= widths[1] + 1, str(widths))
            page.set_viewport_size({"width": 1280, "height": 900})

            print("Work done meanwhile, then restoring the named copy")
            self.post("/api/projects", {"code": "SINCE", "title": "Made since"})
            meanwhile = _fingerprint(self.store.path)
            page.reload()
            wait_until(lambda: "Made since" in self.projects_shown())
            self.open_list()
            said = self.restore_from_page(safety.name, "Restored.")
            self.check("the notice goes away", not notice.is_visible() and notice.text_content() == "" and "RECOVERY" not in said, said)
            self.check("all the earlier data is back", _fingerprint(self.store.path) == self.before
                       and self.projects_shown() == ["Keep me", "Added later"], str(self.projects_shown()))
            newest = self.safety()[0]
            self.check("the work done meanwhile was saved first, in the copy the page names",
                       newest != safety and _fingerprint(newest) == meanwhile and newest.name.removesuffix(".sqlite3") in said, said)
            self.check("no backup was changed or removed", self.backup.read_bytes() == whole and _fingerprint(safety) == self.before
                       and len(list(backup_dir(self.store).iterdir())) == 3, str([p.name for p in backup_dir(self.store).iterdir()]))
            page.reload()
            wait_until(lambda: "Added later" in self.projects_shown())
            self.check("and stays away after a reload", not notice.is_visible())
            self.chat("Does it still work?", code="LATER")
            self.check("no working files are left", sorted(p.name for p in self.data.iterdir() if p.suffix != ".json") == ["backups", "local-ai.sqlite3"],
                       str([p.name for p in self.data.iterdir()]))

            problems = errors.problems(origins, [(400, "/api/backups/restore"), (500, "/api/backups/restore")])
            self.check("no other browser console errors", not problems, json.dumps(problems))
            self.check("the page requests nothing outside this computer", not outside, json.dumps(outside[:5]))
            browser.close()
        print(f"\n{sum(self.results)} of {len(self.results)} restore checks passed. Screenshots: {SHOTS}")
        self.assertTrue(all(self.results))


def main() -> int:
    result = unittest.TestResult()
    RestoreRecoveryInTheBrowser("test_everything").run(result)
    for _test, trace in result.errors + result.failures:
        if NoBrowser.__name__ + ":" in trace:
            print("NOT RUN: " + trace.strip().splitlines()[-1].split(": ", 1)[1])
            return 2
        print(trace)
    return 0 if result.wasSuccessful() and result.testsRun == 1 else 1


if __name__ == "__main__":
    raise SystemExit(main())
