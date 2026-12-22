import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

# The app is one downloadable file with a .pyw extension, so load it by path.
PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "fm1-firmwares-grabr.pyw")
_loader = importlib.machinery.SourceFileLoader("grabr", PATH)
s = importlib.util.module_from_spec(importlib.util.spec_from_loader("grabr", _loader))
sys.modules["grabr"] = s
_loader.exec_module(s)

DATA = b"fwsc-bytes-v1"
SHA = hashlib.sha256(DATA).hexdigest()


def entry(**kw):
    e = {"id": "h1", "name": "h1", "author": "Jake", "kind": "synth", "repo": "jakehandy/h1",
         "version": "0.4.0", "tag": "v0.4.0", "sha256": SHA, "pkg": "fw/h1-0.4.0.fwsc", "chip": "new"}
    e.update(kw)
    return e


def fake_fetch(files, api=None):
    """files: url->bytes. api: url->json-able. Missing url raises s.NotFound."""
    def f(url):
        if url in files:
            return files[url]
        if api and url in api:
            return json.dumps(api[url]).encode()
        raise s.NotFound(url)
    return f


URL = "https://github.com/jakehandy/h1/releases/download/v0.4.0/h1-0.4.0.fwsc"
DEFAULT_DIR = "firmwares_ffgrabr"


class Base(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.root = self.t.name

    def tearDown(self):
        self.t.cleanup()

    def fw(self, **kw):
        return s.parse_catalog({"firmwares": [entry(**kw)]})[0]


class Core(Base):
    def test_parse_catalog(self):
        fw = self.fw()
        self.assertEqual((fw.id, fw.repo, fw.version, fw.tag, fw.sha256, fw.pkg_name, fw.chip),
                         ("h1", "jakehandy/h1", "0.4.0", "v0.4.0", SHA, "h1-0.4.0.fwsc", "new"))

    def test_downloads_flat_by_default(self):
        r = s.sync_one(self.fw(), self.root, fake_fetch({URL: DATA}))
        self.assertEqual(r, "downloaded")
        self.assertEqual(os.listdir(self.root), ["h1-0.4.0.fwsc"])
        with open(os.path.join(self.root, "h1-0.4.0.fwsc"), "rb") as f:
            self.assertEqual(f.read(), DATA)
        self.assertEqual(s.installed(self.root, "h1"), "0.4.0")

    def test_downloads_into_per_firmware_folder_when_not_flat(self):
        s.sync_one(self.fw(), self.root, fake_fetch({URL: DATA}), flat=False)
        self.assertEqual(os.listdir(self.root), ["h1"])
        self.assertEqual(os.listdir(os.path.join(self.root, "h1")), ["h1-0.4.0.fwsc"])
        self.assertEqual(s.installed(self.root, "h1", flat=False), "0.4.0")
        self.assertIsNone(s.installed(self.root, "h1", flat=True))

    def test_sha_mismatch_writes_nothing(self):
        with self.assertRaises(s.SyncError):
            s.sync_one(self.fw(), self.root, fake_fetch({URL: b"tampered"}))
        self.assertEqual(os.listdir(self.root), [])

    def test_missing_sha_refused(self):
        with self.assertRaises(s.SyncError):
            s.sync_one(self.fw(sha256=""), self.root, fake_fetch({URL: DATA}))
        self.assertEqual(os.listdir(self.root), [])

    def test_path_escape_rejected(self):
        for bad in ({"id": "../x"}, {"id": "a/b"}, {"version": "../x"}, {"version": "1\\..\\x"}):
            for flat in (True, False):
                with self.assertRaises(s.SyncError):
                    s.sync_one(self.fw(**bad), self.root, fake_fetch({URL: DATA}), flat=flat)
        self.assertEqual(os.listdir(self.root), [])

    def test_api_fallback_when_asset_name_differs(self):
        fw = self.fw(id="niagara", repo="e/niagara-drift", tag="v0.5", version="0.5", pkg="fw/niagara-0.5.fwsc")
        real = "https://github.com/e/niagara-drift/releases/download/v0.5/niagara-drift-0.5.fwsc"
        api = {"https://api.github.com/repos/e/niagara-drift/releases/tags/v0.5": {"assets": [
            {"name": "SHA256SUMS", "browser_download_url": "https://x/SHA256SUMS"},
            {"name": "niagara-drift-0.5.fwsc", "browser_download_url": real}]}}
        r = s.sync_one(fw, self.root, fake_fetch({real: DATA}, api))
        self.assertEqual(r, "downloaded")
        self.assertEqual(s.installed(self.root, "niagara"), "0.5")

    def test_full_url_in_catalogue_is_used_and_file_named_by_id(self):
        u = "https://github.com/o/MIKU-FM1/releases/download/v0.9/miku-fm-0.9.fwsc"
        fw = self.fw(id="mikufm", pkg=u, version="0.9", tag="v0.9", repo="o/MIKU-FM1")
        s.sync_one(fw, self.root, fake_fetch({u: DATA}))
        self.assertEqual(os.listdir(self.root), ["mikufm-0.9.fwsc"])

    def test_empty_version_falls_back_to_tag(self):
        self.assertEqual(self.fw(version="", tag="v0.1.2").version, "0.1.2")

    def test_latest_tag_version_is_tracked_like_any_other(self):
        u = "https://github.com/jakehandy/h1/releases/download/latest/h1-latest.fwsc"
        fw = self.fw(version="", tag="latest", pkg="fw/h1-latest.fwsc")
        s.sync_one(fw, self.root, fake_fetch({u: DATA}))
        self.assertEqual(s.installed(self.root, "h1"), "latest")
        self.assertEqual(s.sync_status(fw, self.root), "up to date")

    def test_up_to_date_skips_download(self):
        s.sync_one(self.fw(), self.root, fake_fetch({URL: DATA}))
        r = s.sync_one(self.fw(), self.root, fake_fetch({}))  # any fetch would raise
        self.assertEqual(r, "up-to-date")

    def test_keeps_newest_two_and_leaves_prefix_siblings_alone(self):
        sibling = os.path.join(self.root, "h1-bt-1.0.fwsc")
        with open(sibling, "wb") as f:
            f.write(b"other firmware")
        for i, v in enumerate(["0.1.0", "0.2.0", "0.3.0"]):
            data = DATA + v.encode()
            u = f"https://github.com/jakehandy/h1/releases/download/v{v}/h1-{v}.fwsc"
            s.sync_one(self.fw(version=v, tag="v" + v, sha256=hashlib.sha256(data).hexdigest(), pkg=f"fw/h1-{v}.fwsc"),
                       self.root, fake_fetch({u: data}))
            os.utime(os.path.join(self.root, f"h1-{v}.fwsc"), (1000 + i, 1000 + i))
        self.assertEqual(sorted(os.listdir(self.root)), ["h1-0.2.0.fwsc", "h1-0.3.0.fwsc", "h1-bt-1.0.fwsc"])
        self.assertEqual(s.installed(self.root, "h1"), "0.3.0")


class Settings(Base):
    def path(self):
        return os.path.join(self.root, "selected-firmwares.json")

    def test_defaults_nothing_ticked_flat_default_output_and_create_nothing(self):
        self.assertEqual(s.load_settings(self.path()), {"selected": [], "flat": True, "output": None})
        self.assertEqual(os.listdir(self.root), [])

    def test_roundtrip(self):
        st = {"selected": ["h1", "sloop"], "flat": False, "output": "X"}
        s.save_settings(self.path(), st)
        self.assertEqual(s.load_settings(self.path()), st)

    def test_unreadable_file_raises_and_is_never_overwritten(self):
        with open(self.path(), "w") as f:
            f.write("{not json")
        with self.assertRaises(s.SyncError):
            s.load_settings(self.path())
        with open(self.path()) as f:
            self.assertEqual(f.read(), "{not json")

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores permissions")
    def test_unwritable_folder_gives_a_clear_error(self):
        ro = os.path.join(self.root, "ro")
        os.mkdir(ro)
        os.chmod(ro, 0o500)
        try:
            with self.assertRaises(s.SyncError) as cm:
                s.save_settings(os.path.join(ro, "selected-firmwares.json"), s.load_settings(self.path()))
            self.assertIn("move", str(cm.exception).lower())
        finally:
            os.chmod(ro, 0o700)

    def test_output_defaults_next_to_the_settings_file(self):
        st = s.load_settings(self.path())
        self.assertEqual(s.output_dir(st, self.root), os.path.join(self.root, DEFAULT_DIR))

    def test_custom_output_wins_and_default_follows_the_folder_when_moved(self):
        self.assertEqual(s.output_dir({"output": "/somewhere/else"}, self.root), "/somewhere/else")
        with tempfile.TemporaryDirectory() as moved:
            self.assertEqual(s.output_dir({"output": None}, moved), os.path.join(moved, DEFAULT_DIR))


class Sync(Base):
    def catalogue_fetch(self):
        return fake_fetch({s.CATALOG_URL: json.dumps({"firmwares": [entry()]}).encode(), URL: DATA})

    def test_first_sync_creates_default_output_next_to_settings(self):
        st = {"selected": ["h1"], "flat": True, "output": None}
        res = s.sync_selected(st, self.root, fetch=self.catalogue_fetch(), log=lambda m: None)
        self.assertEqual(res, {"h1": "downloaded"})
        self.assertEqual(os.listdir(os.path.join(self.root, DEFAULT_DIR)), ["h1-0.4.0.fwsc"])
        self.assertEqual(os.listdir(self.root), [DEFAULT_DIR])  # settings file is not created by syncing

    def test_nothing_ticked_creates_no_folder(self):
        st = {"selected": [], "flat": True, "output": None}
        self.assertEqual(s.sync_selected(st, self.root, fetch=self.catalogue_fetch(), log=lambda m: None), {})
        self.assertEqual(os.listdir(self.root), [])

    def test_custom_output_gets_the_files_and_default_folder_stays_absent(self):
        with tempfile.TemporaryDirectory() as out:
            st = {"selected": ["h1"], "flat": True, "output": out}
            s.sync_selected(st, self.root, fetch=self.catalogue_fetch(), log=lambda m: None)
            self.assertEqual(os.listdir(out), ["h1-0.4.0.fwsc"])
        self.assertEqual(os.listdir(self.root), [])


class Order(Base):
    def test_ticked_first_then_requested_order_within_each_group(self):
        fws = [self.fw(id=i, name=n, version="1") for i, n in
               [("a", "Delta"), ("b", "Alpha"), ("c", "Charlie"), ("d", "Bravo")]]
        by_name = lambda fw: fw.name.lower()
        got = [f.id for f in s.ticked_first(fws, {"a", "c"}, by_name)]
        self.assertEqual(got, ["c", "a", "b", "d"])  # Charlie, Delta | Alpha, Bravo
        got = [f.id for f in s.ticked_first(fws, {"a", "c"}, by_name, reverse=True)]
        self.assertEqual(got, ["a", "c", "d", "b"])  # Delta, Charlie | Bravo, Alpha

    def test_nothing_ticked_is_plain_sort(self):
        fws = [self.fw(id=i, name=n) for i, n in [("a", "B"), ("b", "A")]]
        self.assertEqual([f.id for f in s.ticked_first(fws, set(), lambda f: f.name)], ["b", "a"])

    def test_ticked_ids_missing_from_list_are_ignored(self):
        fws = [self.fw(id="a")]
        self.assertEqual([f.id for f in s.ticked_first(fws, {"zzz"}, lambda f: f.name)], ["a"])


class Status(Base):
    def test_release_date_parsed(self):
        self.assertEqual(self.fw(published="2026-11-27T05:58:46Z").released, "2026-11-27")
        self.assertEqual(self.fw(date="2026-11-04").released, "2026-11-04")
        self.assertEqual(self.fw().released, "")

    def test_list_kind_is_flattened_to_text(self):
        self.assertEqual(self.fw(kind=["groove", "synth"]).kind, "groove, synth")

    def test_readme_link(self):
        self.assertEqual(self.fw().readme, "https://github.com/jakehandy/h1#readme")

    def test_status_not_synced_up_to_date_update_in_both_layouts(self):
        for flat in (True, False):
            with tempfile.TemporaryDirectory() as root:
                fw = self.fw()
                self.assertEqual(s.sync_status(fw, root, flat), "not synced")
                s.sync_one(fw, root, fake_fetch({URL: DATA}), flat=flat)
                self.assertEqual(s.sync_status(fw, root, flat), "up to date")
                newer = self.fw(version="0.5.0", tag="v0.5.0", pkg="fw/h1-0.5.0.fwsc")
                self.assertEqual(s.sync_status(newer, root, flat), "update: 0.4.0 \u2192 0.5.0")

    def test_status_of_a_missing_output_folder_is_not_synced(self):
        self.assertEqual(s.sync_status(self.fw(), os.path.join(self.root, "nope")), "not synced")


class Cli(Base):
    def path(self):
        return os.path.join(self.root, "selected-firmwares.json")

    def test_list_survives_cp1252_console(self):
        fws = s.parse_catalog({"firmwares": [entry(author="Milo\u0107")]})
        raw = io.BytesIO()
        out = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
        with mock.patch.object(s, "fetch_catalog", return_value=fws), mock.patch("sys.stdout", out):
            rc = s.main(["--settings", self.path(), "list"])
        out.flush()
        self.assertEqual(rc, 0)
        self.assertIn(b"Milo", raw.getvalue())

    def test_select_persists_and_creates_only_the_settings_file(self):
        self.assertEqual(s.main(["--settings", self.path(), "select", "h1", "sloop"]), 0)
        self.assertEqual(s.load_settings(self.path())["selected"], ["h1", "sloop"])
        self.assertEqual(os.listdir(self.root), ["selected-firmwares.json"])

    def test_set_output_and_layout_persist_and_default_resets(self):
        out = os.path.join(self.root, "out")
        with mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(s.main(["--settings", self.path(), "set", "--output", out, "--layout", "folders"]), 0)
            st = s.load_settings(self.path())
            self.assertEqual((st["output"], st["flat"]), (out, False))
            self.assertFalse(os.path.exists(out))  # choosing a folder does not create it
            self.assertEqual(s.main(["--settings", self.path(), "set", "--output", "default"]), 0)
        self.assertIsNone(s.load_settings(self.path())["output"])


if __name__ == "__main__":
    unittest.main()


class DevSiteOnly(Base):
    SITE = "https://dev.example/h1"

    def fw_site(self):
        return self.fw(tag=None, release=self.SITE)

    def test_no_tag_and_no_full_url_means_dev_site_only(self):
        self.assertTrue(self.fw_site().dev_only)
        self.assertFalse(self.fw().dev_only)
        self.assertFalse(self.fw(tag=None, pkg="https://x.example/h1.fwsc").dev_only)

    def test_readme_link_goes_to_the_dev_site(self):
        self.assertEqual(self.fw_site().readme, self.SITE)

    def test_status_says_dev_site_only(self):
        self.assertEqual(s.sync_status(self.fw_site(), self.root), "dev site only")

    def test_sync_skips_it_without_error_and_without_download(self):
        cat = fake_fetch({s.CATALOG_URL: json.dumps({"firmwares": [entry(tag=None, release=self.SITE)]}).encode()})
        logs = []
        st = {"selected": ["h1"], "flat": True, "output": None}
        res = s.sync_selected(st, self.root, fetch=cat, log=logs.append)
        self.assertEqual(res, {"h1": "skipped: dev site only, " + self.SITE})
        self.assertFalse(any(v.startswith("error") for v in res.values()))
        self.assertEqual(os.listdir(self.root), [])

