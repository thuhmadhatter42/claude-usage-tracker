"""I4 installer + I5 double-click wrapper (W3-D).

The installer runs in a temp HOME against PATH stubs for xcode-select, spctl, osascript, open, pgrep and
sw_vers. The "release host" is a temp folder holding a fake jusage-latest.dmg (a DMG made with the real
hdiutil around a fake jusage.app that carries the real engine). /Applications is never touched
(JUSAGE_APPS_DIR), no real app is opened, no real Keychain or Claude folder is read.
"""
import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import unittest
from pathlib import Path

from tests.install import harness as h

INSTALL = h.ROOT / "install.sh"
COMMAND = h.ROOT / "install.command"
_DMG = {}


def tearDownModule():
    h.cleanup_all()


RECORDER = """import json, os, sys
with open(os.environ["JUSAGE_RECORD"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1:3] == ["config", "get"]:
    print("")
"""


def fake_dmg(version=h.VERSION, recorder=False, bundle_id=h.APP_ID) -> Path:
    key = (version, recorder, bundle_id)
    if key in _DMG and _DMG[key].exists():
        return _DMG[key]
    d = h.scratch()
    src = d / "src"
    app = src / "jusage.app" / "Contents"
    (app / "Resources").mkdir(parents=True)
    (app / "MacOS").mkdir()
    with open(app / "Info.plist", "wb") as f:
        plistlib.dump({"CFBundleIdentifier": bundle_id, "CFBundleExecutable": "Jusage",
                       "CFBundleShortVersionString": version, "LSMinimumSystemVersion": "13.0"}, f)
    (app / "MacOS" / "Jusage").write_text("#!/bin/sh\n")
    shutil.copytree(h.ROOT / "engine", app / "Resources" / "engine", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    if recorder:   # an engine that only records its arguments: tests the installer's calls, not the engine
        (app / "Resources" / "engine" / "claude_usage.py").write_text(RECORDER)
    shutil.copy2(h.ROOT / "VERSION", app / "Resources" / "VERSION")
    host = d / "host"
    host.mkdir()
    r = subprocess.run(["hdiutil", "create", "-quiet", "-volname", "jusage", "-srcfolder", str(src), "-format", "UDZO",
                        "-ov", str(host / "jusage-latest.dmg")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    _DMG[key] = host
    return host


def hdiutil_info() -> str:
    return subprocess.run(["hdiutil", "info"], capture_output=True, text=True).stdout


def still_attached(tmp, info=hdiutil_info, tries=20, pause=0.5) -> bool:
    """True if a disk image under `tmp` is still attached after waiting for the disk-image daemon to
    finish tearing it down (a detached volume's device node lingers for a moment)."""
    import time
    for i in range(tries):
        if str(tmp) not in info():
            return False
        if i < tries - 1:
            time.sleep(pause)
    return True


class StillAttachedTests(unittest.TestCase):
    def test_a_lingering_device_that_goes_away_is_not_a_leak(self):
        calls = iter(["x /tmp/t/a.dmg", "x /tmp/t/a.dmg", "clean"])
        self.assertFalse(still_attached("/tmp/t", info=lambda: next(calls), pause=0))

    def test_an_image_that_stays_attached_is_a_leak(self):
        self.assertTrue(still_attached("/tmp/t", info=lambda: "x /tmp/t/a.dmg", tries=3, pause=0))


# codesign as the installer uses it, signed by FAKE_TEAM (J's team unless a test says otherwise):
# `--verify ... -R=<requirement>` passes only when the requirement names that team; `-dv` prints it.
CODESIGN_STUB = r"""#!/bin/bash
echo "codesign $*" >> '@CALLS@'
team="${FAKE_TEAM:-9WTFGV63S2}"
case " $* " in
  *" -dv "*) echo "Authority=Developer ID Application: Someone ($team)" >&2; echo "TeamIdentifier=$team" >&2; exit 0 ;;
  *" --verify "*) case "$*" in *"\"$team\""*) exit 0 ;; *) echo "test-requirement: code failed to satisfy specified code requirement(s)" >&2; exit 3 ;; esac ;;
esac
exit 1
"""


class Installer(unittest.TestCase):
    def setUp(self):
        self.tmp = h.scratch()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.stubs = self.tmp / "stubs"
        self.stubs.mkdir()
        self.apps = self.tmp / "Apps"
        self.apps.mkdir()
        self.calls = self.tmp / "calls.log"
        self.trashed = self.tmp / "trashed"
        h.stub_trash(self.stubs, self.trashed)
        for name in ("open", "osascript"):
            h.write_exe(self.stubs / name, f"#!/bin/bash\necho \"{name} $*\" >> '{self.calls}'\nexit 0\n")
        h.write_exe(self.stubs / "spctl", f"#!/bin/bash\necho \"spctl $*\" >> '{self.calls}'\necho 'accepted source=Notarized Developer ID'\nexit 0\n")
        h.write_exe(self.stubs / "codesign", CODESIGN_STUB.replace("@CALLS@", str(self.calls)))
        h.write_exe(self.stubs / "pgrep", "#!/bin/bash\nexit 1\n")
        h.write_exe(self.stubs / "xcode-select", "#!/bin/bash\n[ \"$1\" = \"-p\" ] && { echo /Library/Developer/CommandLineTools; exit 0; }\nexit 0\n")
        h.write_exe(self.stubs / "sw_vers", "#!/bin/bash\n[ \"$1\" = \"-productVersion\" ] && { echo 14.5; exit 0; }\nexec /usr/bin/sw_vers \"$@\"\n")

        self.addCleanup(self.no_disk_image_left_attached)

    def no_disk_image_left_attached(self):
        self.assertFalse(still_attached(self.tmp), "install.sh left its disk image attached")

    def env(self, **extra):
        base = {"JUSAGE_APPS_DIR": str(self.apps), "JUSAGE_TRASH": str(self.stubs / "trash"),
                "JUSAGE_DOWNLOAD_BASE": "file://" + str(fake_dmg())}
        base.update(extra)
        return h.clean_env(self.home, self.stubs, extra=base)

    def install(self, *args, timeout=120, **extra):
        return h.run(["bash", INSTALL, *args], env=self.env(**extra), cwd=self.tmp, timeout=timeout)

    def engine(self, *args):
        app = self.apps / "jusage.app" / "Contents" / "Resources" / "engine" / "claude_usage.py"
        rc, out = h.run(["python3", "-E", "-s", app, *args], env=h.clean_env(self.home))
        return out.strip()

    @property
    def log(self) -> Path:
        return self.home / ".claude-usage" / "logs" / "install.log"

    def nothing_installed(self):
        self.assertEqual(list(self.apps.iterdir()), [])
        self.assertFalse((self.home / "Applications").exists())
        for rc in (".zshrc", ".bashrc"):
            p = self.home / rc
            self.assertFalse(p.exists() and "alias jusage=" in p.read_text(), rc)


class TestOptions(Installer):
    def test_option_without_value_exits(self):
        for opt in ("--reports", "--user", "--from-source"):
            rc, out = self.install(opt, timeout=20)
            self.assertEqual(rc, 1, (opt, out))
            self.assertIn(opt, out)
            self.assertRegex(out, r"needs a")
        rc, out = self.install("--reports", "--projects", timeout=20)
        self.assertEqual(rc, 1, out)
        self.assertFalse((self.home / ".claude-usage").exists(), "a usage error creates nothing")

    def test_help_is_a_real_usage(self):
        rc, out = self.install("-h")
        self.assertEqual(rc, 0)
        for opt in ("--reports", "--user", "--projects", "--from-source", "--no-launch", "--help"):
            self.assertIn(opt, out)

    def test_docs_list_exactly_the_installer_options(self):
        """RULINGS 42/52: README and AGENT-SETUP name the options install.sh takes, and none it dropped."""
        import re
        rc, out = self.install("-h")
        options = set(re.findall(r"(?m)^  (?:-h, )?(--[a-z-]+)", out))
        self.assertEqual(options, {"--reports", "--user", "--projects", "--from-source", "--no-launch", "--help"})
        readme = (h.ROOT / "README.md").read_text()
        table = set(re.findall(r"(?m)^\| `(--[a-z-]+)", readme))
        self.assertEqual(table, options - {"--help"})
        for doc in ("README.md", "AGENT-SETUP.md"):
            text = (h.ROOT / doc).read_text()
            for gone in ("--dir", "--no-app"):
                self.assertNotRegex(text, re.escape(gone) + r"\b", f"{doc} still names {gone}")
        agent = (h.ROOT / "AGENT-SETUP.md").read_text()
        for opt in ("--user", "--reports", "--projects", "--no-launch", "--from-source"):
            self.assertIn(opt, agent)

    def test_unknown_option(self):
        rc, out = self.install("--dir", "x")
        self.assertEqual(rc, 1)
        self.assertIn("--dir", out)

    def test_home_dotdot_refused(self):
        rc, out = self.install("--from-source", str(self.home) + "/../x", "--no-launch")
        self.assertEqual(rc, 1, out)
        self.assertIn("inside your home", out)
        self.assertFalse((self.tmp / "x").exists())
        self.nothing_installed()

    def test_symlink_out_of_home_refused(self):
        (self.home / "escape").symlink_to(self.tmp)
        rc, out = self.install("--from-source", str(self.home / "escape" / "y"))
        self.assertEqual(rc, 1, out)
        self.assertIn("inside your home", out)
        self.assertFalse((self.tmp / "y").exists())

    def test_non_empty_non_jusage_folder_refused(self):
        d = self.home / "stuff"
        d.mkdir()
        (d / "precious.txt").write_text("keep")
        rc, out = self.install("--from-source", str(d), timeout=30)
        self.assertEqual(rc, 1, out)
        self.assertIn("not a jusage install", out)
        self.assertEqual((d / "precious.txt").read_text(), "keep")


class TestPrerequisites(Installer):
    def test_clt_wait_times_out(self):
        h.write_exe(self.stubs / "xcode-select", f"#!/bin/bash\necho \"xcode-select $*\" >> '{self.calls}'\n[ \"$1\" = \"-p\" ] && exit 2\nexit 0\n")
        rc, out = self.install(JUSAGE_CLT_TIMEOUT="2", JUSAGE_CLT_POLL="1", timeout=60)
        self.assertEqual(rc, 1, out)
        self.assertIn("Command Line Tools", out)
        self.assertIn("install.log", out)
        self.assertIn("xcode-select --install", self.calls.read_text())
        self.nothing_installed()

    def test_old_macos_refused_before_any_download(self):
        h.write_exe(self.stubs / "sw_vers", "#!/bin/bash\necho 12.7.6\n")
        rc, out = self.install(JUSAGE_DOWNLOAD_BASE="file:///nonexistent")
        self.assertEqual(rc, 1)
        self.assertIn("macOS 13", out)
        self.assertIn("--from-source", out)
        self.nothing_installed()

    def test_python_too_old_refused(self):
        h.write_exe(self.stubs / "python3", "#!/bin/bash\nexit 1\n")
        rc, out = self.install(JUSAGE_PYTHONS=str(self.stubs / "python3"))
        self.assertEqual(rc, 1)
        self.assertIn("Python 3.9", out)
        self.nothing_installed()


class TestDownloadInstall(Installer):
    def test_installs_app_alias_scan_and_opens(self):
        rc, out = self.install()
        self.assertEqual(rc, 0, out)
        app = self.apps / "jusage.app"
        self.assertTrue((app / "Contents" / "Resources" / "engine" / "claude_usage.py").is_file())
        calls = self.calls.read_text()
        self.assertIn("spctl", calls)
        self.assertRegex(calls, r"open -a .*jusage\.app --args --set-python /")
        zshrc = (self.home / ".zshrc").read_text()
        self.assertEqual(zshrc.count("alias jusage="), 1)
        self.assertIn("Contents/Resources/engine/bin/jusage", zshrc)
        self.assertTrue((self.home / ".claude-usage" / "usage.db").exists(), "first scan ran")
        first = subprocess.run(["id", "-F"], capture_output=True, text=True).stdout.split()[0]
        self.assertEqual(self.engine("config", "get", "user"), first)
        self.assertTrue(self.log.is_file())
        self.assertIn("installed", self.log.read_text())
        self.assertEqual(oct(self.log.parent.parent.stat().st_mode & 0o777), "0o700")

    def test_no_launch_still_records_python(self):
        rc, out = self.install("--no-launch")
        self.assertEqual(rc, 0, out)
        self.assertNotRegex(self.calls.read_text(), r"(?m)^open ")
        self.assertTrue(os.path.isabs(self.engine("config", "get", "python")))

    def test_projects_alone_remembered(self):
        rc, out = self.install("--projects", "--no-launch")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.engine("config", "get", "share_projects"), "true")

    def test_reports_and_user_shared(self):
        # The recording engine keeps this about the installer's calls (the engine has its own tests).
        rec = self.tmp / "record.jsonl"
        reports = self.home / "sync" / "reports"
        rc, out = self.install("--reports", str(reports), "--user", "Mary Jane", "--projects", "--no-launch",
                               JUSAGE_DOWNLOAD_BASE="file://" + str(fake_dmg(recorder=True)), JUSAGE_RECORD=str(rec))
        self.assertEqual(rc, 0, out)
        calls = [json.loads(l) for l in rec.read_text().splitlines()]
        self.assertIn(["share", "--reports", str(reports), "--user", "Mary Jane", "--projects"], calls)
        self.assertLess(calls.index(["scan"]), calls.index(["share", "--reports", str(reports), "--user", "Mary Jane", "--projects"]))
        self.assertIn(["dashboard"], calls)

    def test_default_name_is_first_word_of_full_name(self):
        rec = self.tmp / "record.jsonl"
        rc, out = self.install("--no-launch", JUSAGE_DOWNLOAD_BASE="file://" + str(fake_dmg(recorder=True)), JUSAGE_RECORD=str(rec))
        self.assertEqual(rc, 0, out)
        first = subprocess.run(["id", "-F"], capture_output=True, text=True).stdout.split()[0]
        self.assertIn(["set-user", first], [json.loads(l) for l in rec.read_text().splitlines()])

    def test_upgrade_quits_app_and_trashes_old(self):
        self.assertEqual(self.install("--no-launch")[0], 0)
        (self.apps / "jusage.app" / "marker").write_text("old")
        counter = self.tmp / "pgrep.n"
        h.write_exe(self.stubs / "pgrep", f"#!/bin/bash\nn=$(cat '{counter}' 2>/dev/null || echo 0)\necho $((n+1)) > '{counter}'\n[ \"$n\" -eq 0 ] && exit 0\nexit 1\n")
        rc, out = self.install("--no-launch")
        self.assertEqual(rc, 0, out)
        self.assertIn("quit", self.calls.read_text())
        self.assertFalse((self.apps / "jusage.app" / "marker").exists())
        self.assertTrue(any((p / "marker").exists() for p in self.trashed.iterdir()))
        self.assertEqual([p.name for p in self.apps.iterdir()], ["jusage.app"], "no hidden leftovers")
        self.assertEqual((self.home / ".zshrc").read_text().count("alias jusage="), 1)

    def test_the_old_app_is_asked_for_in_either_case_and_stopped_if_it_will_not_quit(self):
        killed = self.tmp / "killed"
        h.write_exe(self.stubs / "pgrep", f"#!/bin/bash\necho \"pgrep $*\" >> '{self.calls}'\n[ -e '{killed}' ] && exit 1\necho 4242\n")
        h.write_exe(self.stubs / "xargs", f"#!/bin/bash\ntouch '{killed}'\n")
        rc, out = self.install("--no-launch", JUSAGE_QUIT_WAIT="1")
        self.assertEqual(rc, 0, out)
        self.assertRegex(self.calls.read_text(), r"pgrep -U \d+ -x \[Jj\]usage")
        self.assertTrue(killed.exists())

    def test_python_is_recorded_before_the_app_opens(self):
        self.assertEqual(self.install()[0], 0)
        self.assertTrue(os.path.isabs(self.engine("config", "get", "python")))

    def test_the_first_good_python_in_the_list_is_recorded_by_its_own_path(self):
        link = self.tmp / "stable" / "python3"
        link.parent.mkdir()
        link.symlink_to(sys.executable)
        rc, out = self.install("--no-launch", JUSAGE_PYTHONS=f"/nowhere/python3:{link}")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.engine("config", "get", "python"), str(link))

    def test_a_newer_installed_app_is_left_alone(self):
        self.assertEqual(self.install("--no-launch")[0], 0)
        info = self.apps / "jusage.app" / "Contents" / "Info.plist"
        subprocess.run(["plutil", "-replace", "CFBundleShortVersionString", "-string", "99.0.0", str(info)], check=True)
        rc, out = self.install("--no-launch")
        self.assertEqual(rc, 0, out)
        self.assertIn("newer than the latest release", out)
        self.assertIn("recorded Python", out)
        self.assertIn(b"99.0.0", info.read_bytes())

    def old_checkout(self, where):
        where.mkdir(parents=True)
        (where / "claude_usage.py").write_text("raise SystemExit('old engine ran')\n")
        h.write_exe(where / "jusage", "#!/bin/bash\necho old command ran\n")
        (where / "jusage.app").mkdir()
        (self.home / ".zshrc").write_text(f"alias jusage='{where}/jusage'\n")

    def test_the_old_command_and_engine_run_the_new_ones(self):
        for name in ("jusage", "code/it's here"):
            with self.subTest(name):
                where = self.home / name
                self.old_checkout(where)
                rc, out = self.install("--no-launch")
                self.assertEqual(rc, 0, out)
                env = h.clean_env(self.home)
                for cmd in (["bash", where / "jusage"], ["python3", where / "claude_usage.py"]):
                    rc, out = h.run([*cmd, "--version"], env=env)
                    self.assertEqual((rc, out.strip()), (0, h.VERSION))
                self.assertFalse((where / "jusage.app").exists())

    def test_an_install_that_already_shares_shares_again_at_once(self):
        reports = self.home / "sync" / "reports"
        self.assertEqual(self.install("--no-launch", "--reports", str(reports))[0], 0)
        for f in reports.iterdir():
            f.unlink()
        rc, out = self.install("--no-launch")
        self.assertEqual(rc, 0, out)
        self.assertIn("shared into", out)
        self.assertTrue(list(reports.glob("*.r3")))
        shutil.rmtree(reports.parent)
        rc, out = self.install("--no-launch")
        self.assertEqual(rc, 0, out)
        self.assertIn("could not share into", out)

    def test_old_upgrade_command_reaches_the_installer(self):
        repo = self.tmp / "checkout"
        (repo / "menubar").mkdir(parents=True)
        for rel in ("install.sh", "menubar/build.sh"):
            (repo / rel).write_bytes((h.ROOT / rel).read_bytes())
        rc, out = h.run(["bash", repo / "menubar" / "build.sh", repo], env=self.env(), cwd=self.tmp)
        self.assertEqual(rc, 0, out)
        self.assertTrue((repo / "jusage.app" / "Contents" / "Info.plist").is_file())
        self.assertTrue((self.apps / "jusage.app").is_dir())

    def test_apps_dir_not_writable_goes_to_home_applications(self):
        self.apps.chmod(0o555)
        try:
            rc, out = self.install("--no-launch")
        finally:
            self.apps.chmod(0o755)
        self.assertEqual(rc, 0, out)
        self.assertTrue((self.home / "Applications" / "jusage.app").is_dir())
        self.assertIn("~/Applications", out)

    def test_download_failure_leaves_nothing(self):
        rc, out = self.install(JUSAGE_DOWNLOAD_BASE="file://" + str(self.tmp / "nowhere"))
        self.assertEqual(rc, 1)
        self.assertIn("install.log", out)
        self.assertEqual(len([l for l in out.splitlines() if l.strip()][-1:]), 1)
        self.nothing_installed()
        self.assertTrue(self.log.is_file())

    def test_gatekeeper_rejection_leaves_nothing(self):
        h.write_exe(self.stubs / "spctl", "#!/bin/bash\necho rejected >&2\nexit 3\n")
        rc, out = self.install()
        self.assertEqual(rc, 1)
        self.assertIn("install.log", out)
        self.nothing_installed()

    def test_other_developer_team_refused(self):
        """Review-security 4: notarized by somebody is not enough; only J's team (9WTFGV63S2) installs."""
        rc, out = self.install(FAKE_TEAM="ABCDE12345")
        self.assertEqual(rc, 1, out)
        self.assertIn("9WTFGV63S2", out)
        self.nothing_installed()

    def test_disk_image_and_app_checked_against_the_team(self):
        rc, out = self.install()
        self.assertEqual(rc, 0, out)
        verifies = [l for l in self.calls.read_text().splitlines() if l.startswith("codesign --verify")]
        self.assertEqual(len(verifies), 2, verifies)
        self.assertTrue(verifies[0].endswith("jusage.dmg"), verifies[0])
        self.assertTrue(verifies[1].endswith("jusage.app"), verifies[1])
        for v in verifies:
            self.assertIn('certificate leaf[subject.OU] = "9WTFGV63S2"', v)

    def test_wrong_bundle_id_refused(self):
        # Built straight from a source folder: mounting the good DMG to copy it raced the disk-image
        # daemon in the full suite and left attached images behind.
        host = fake_dmg(bundle_id="com.example.other")
        rc, out = self.install(JUSAGE_DOWNLOAD_BASE="file://" + str(host))
        self.assertEqual(rc, 1)
        self.assertIn("bundle id", out)
        self.nothing_installed()


class TestFromSource(Installer):
    def setUp(self):
        super().setUp()
        self.url = "file://" + str(h.ROOT)

    def test_alias_with_space_and_pipe_in_path(self):
        (self.home / ".bashrc").write_text("# mine\n")
        target = self.home / "my jusage|x"
        for _ in range(2):   # the second run must replace the alias line, not add one
            rc, out = self.install("--from-source", str(target), "--no-launch", JUSAGE_REPO_URL=self.url)
            self.assertEqual(rc, 0, out)
        for rc_file in (".zshrc", ".bashrc"):
            text = (self.home / rc_file).read_text()
            self.assertEqual(text.count("alias jusage="), 1, rc_file)
        self.assertIn("# mine", (self.home / ".bashrc").read_text())
        r = subprocess.run(["bash", "-c", f"shopt -s expand_aliases\n. '{self.home}/.zshrc'\njusage --version"],
                           env=h.clean_env(self.home), capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), h.VERSION, r.stderr)
        self.assertFalse((self.apps / "jusage.app").exists(), "a source install builds no app")

    def test_apostrophe_in_path(self):
        target = self.home / "it's here"
        rc, out = self.install("--from-source", str(target), "--no-launch", JUSAGE_REPO_URL=self.url)
        self.assertEqual(rc, 0, out)
        r = subprocess.run(["bash", "-c", f"shopt -s expand_aliases\n. '{self.home}/.zshrc'\njusage --version"],
                           env=h.clean_env(self.home), capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), h.VERSION, r.stderr)

    def test_shell_characters_in_path_refused(self):
        """Review-security 7: the alias body is double-quoted, so $, `, " or \\ in the path would be
        run or mangled each time `jusage` is typed. Such a folder is refused before anything happens."""
        for name in ("x$(touch PWNED)", "x`touch PWNED`", 'x"y', "x\\y"):
            with self.subTest(name):
                target = self.home / name
                rc, out = self.install("--from-source", str(target), "--no-launch", JUSAGE_REPO_URL=self.url)
                self.assertEqual(rc, 1, out)
                self.assertIn("must not contain", out)
                self.assertFalse(target.exists())
                self.assertFalse((self.home / ".zshrc").exists() and "alias jusage=" in (self.home / ".zshrc").read_text())
        self.assertEqual(list(self.home.rglob("PWNED")) + list(self.tmp.glob("PWNED")), [])

    def test_existing_install_folder_is_updated_not_refused(self):
        target = self.home / "src"
        self.assertEqual(self.install("--from-source", str(target), "--no-launch", JUSAGE_REPO_URL=self.url)[0], 0)
        rc, out = self.install("--from-source", str(target), "--no-launch", JUSAGE_REPO_URL=self.url)
        self.assertEqual(rc, 0, out)
        self.assertIn("updated", out)


class TestDoubleClick(unittest.TestCase):
    def test_command_passes_args(self):
        tmp = h.scratch()
        folder = tmp / "a folder"
        folder.mkdir()
        shutil.copy2(COMMAND, folder / "install.command")
        h.write_exe(folder / "install.sh", f"#!/bin/bash\nprintf '%s\\n' \"$PWD\" \"$@\" > '{tmp}/seen'\n")
        other = tmp / "elsewhere"
        other.mkdir()
        rc, out = h.run(["bash", folder / "install.command", "--user", "Sam Q", "--projects"], cwd=other)
        self.assertEqual(rc, 0, out)
        seen = (tmp / "seen").read_text().splitlines()
        self.assertEqual(seen[1:], ["--user", "Sam Q", "--projects"])

    def test_command_seeds_nothing_and_needs_its_sibling(self):
        tmp = h.scratch()
        shutil.copy2(COMMAND, tmp / "install.command")
        home = tmp / "home"
        home.mkdir()
        rc, out = h.run(["bash", tmp / "install.command"], env=h.clean_env(home), cwd=tmp)
        self.assertEqual(rc, 1)
        self.assertIn("install.sh", out)
        self.assertEqual(list(home.iterdir()), [] if not (home / "tmp").exists() else [home / "tmp"])


if __name__ == "__main__":
    unittest.main()
