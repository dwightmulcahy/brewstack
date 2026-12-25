"""Exercise the shell entrypoint through a fake local Docker CLI."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "qnap-resource-probe.sh"
DOCKER = r'''#!/bin/sh
case "$1" in
    ps)
        [ "$#" = 9 ] || exit 97
        [ "$5" = "label=com.docker.compose.project=brewstack-probe-test" ] || exit 97
        case "$7" in label=com.docker.compose.service=brewcrm|label=com.docker.compose.service=brewforecast|label=com.docker.compose.service=brewforecast-worker|label=com.docker.compose.service=brew-proxy) ;; *) exit 97 ;; esac
        if [ "$SCENARIO" = missing ]; then exit 0; fi
        printf "%s\n" "${7#label=com.docker.compose.service=}" > "$MOCK_STATE"
        printf '%064d\n' 1
        if [ "$SCENARIO" = duplicate ]; then printf '%064d\n' 2; fi
        ;;
    inspect)
        if [ "$SCENARIO" = wrong-label ]; then printf 'running unrelated brewcrm\n'; exit 0; fi
        # Use the service from the fixed-format ps request without storing
        # private data. The mock records a fixed synthetic service label.
        printf 'running brewstack-probe-test %s\n' "$(cat "$MOCK_STATE")"
        ;;
    stats)
        case "$SCENARIO" in
            malformed) printf 'PRIVATE\n';;
            multiple) printf '1%%|1MiB / 2GiB\n1%%|1MiB / 2GiB\n';;
            failure) printf 'PRIVATE\n' >&2; exit 42;;
            high) printf '99999%%|1MiB / 2GiB\n';;
            *) printf '1.25%%|17MiB / 2GiB\n';;
        esac
        ;;
    *) printf 'PRIVATE\n' >&2; exit 97 ;;
esac
'''


class QnapResourceProbeTests(unittest.TestCase):
    def run_probe(self, scenario="ok", project="brewstack-probe-test"):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, source in {
                "docker": DOCKER,
                "timeout": '#!/bin/sh\n[ "$1" = 8 ] || exit 99\nshift\nexec "$@"\n',
                "sleep": "#!/bin/sh\nexit 0\n",
            }.items():
                path = root / name
                path.write_text(source, encoding="utf-8")
                path.chmod(0o700)
            return subprocess.run(
                ["sh", str(SCRIPT), "--synthetic-project", project],
                env={**os.environ, "PATH": f"{root}:{os.environ['PATH']}",
                     "SCENARIO": scenario, "MOCK_STATE": str(root / "state")},
                capture_output=True, text=True, check=False, timeout=10,
            )

    def test_fixed_numeric_output(self):
        result = self.run_probe()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        rows = result.stdout.splitlines()
        self.assertEqual(len(rows), 13)
        self.assertEqual(rows[1], "brewcrm\t1\tobserved\t1.250\t17825792\t2147483648")
        self.assertEqual(rows[-1], "brew-proxy\t3\tobserved\t1.250\t17825792\t2147483648")
        self.assertNotIn("brewstack-probe-test", result.stdout)

    def test_missing_ambiguous_and_bad_response_fail_closed(self):
        for scenario in ("missing", "duplicate", "wrong-label", "malformed", "multiple", "failure", "high"):
            with self.subTest(scenario=scenario):
                result = self.run_probe(scenario)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout.count("unverified"), 12)
                self.assertNotIn("PRIVATE", result.stdout + result.stderr)

    def test_non_probe_or_injected_project_is_rejected(self):
        for project in ("brewstack", "brewstack-probe-", "brewstack-probe- x", "brewstack-probe-" + "a" * 50):
            with self.subTest(project=project):
                result = self.run_probe(project=project)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertNotIn(project, result.stderr)
