"""Regression tests for the shell OCR interpreter setup."""

import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[2] / "ocr" / "scan.sh"


class OcrShellStartupTests(unittest.TestCase):
    def test_interrupted_review_reuses_ocr_and_saved_pages(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            script = directory / "ocr" / SCRIPT.name
            script.parent.mkdir()
            script.write_bytes(SCRIPT.read_bytes())
            source = directory / "source.pdf"
            source.write_bytes(b"%PDF-1.7\noriginal")
            output = directory / "enhanced.pdf"
            checkpoint = directory / "checkpoint"
            commands = directory / "bin"
            commands.mkdir()
            for name, code in {
                "qpdf": "#!/bin/bash\necho 2\n",
                "python3": ("#!/bin/bash\n"
                            'if [[ "$1" == -c ]]; then exit 0; fi\n'
                            f'exec {shlex.quote(sys.executable)} "$@"\n'),
                "renice": ("#!/bin/bash\n"
                           '[[ "$#" == 4 && "$1" == -n && "$2" == 10 && "$3" == -p && "$4" == "$PPID" ]] || exit 1\n'
                           'echo renice >> "$PDF_MAGIC_TEST_RENICE_LOG"\n'),
                "ocrmypdf": ("#!/bin/bash\n"
                             '[[ "$*" == *"--jobs 2"* && "$OMP_THREAD_LIMIT" == "1" ]] || exit 48\n'
                             'echo ocr >> "$PDF_MAGIC_REVIEW_CHECKPOINT/ocr-calls"\n'
                             'cp "${@: -2:1}" "${@: -1}"\n'),
            }.items():
                shim = commands / name
                shim.write_text(code)
                shim.chmod(0o755)
            (script.parent / "tag.py").write_text(
                "import pathlib, shutil, sys\n"
                "shutil.copyfile(sys.argv[1], sys.argv[2])\n"
                "report = pathlib.Path(sys.argv[sys.argv.index('--report') + 1])\n"
                "report.write_text('{\"blocks\":[{\"type\":\"body\",\"text\":\"content\"}]}')\n"
            )
            setup = directory / "setup"
            setup.mkdir()
            (setup / "ai-ocr.sh").write_text(
                '#!/bin/bash\n'
                'mkdir -p "$(dirname "$1")"\n'
                'cat > "$1" <<\'SH\'\n'
                '#!/bin/bash\n'
                '[[ "$1" == -m && "$2" == ocrmypdf ]] || exit 49\n'
                '[[ "$*" == *"--plugin"* && "$*" == *"--ocr-engine none"* && "$*" == *"--jobs 1"* ]] || exit 49\n'
                '[[ "$PDF_MAGIC_AI_EXTRACT_MODEL" == "custom-ocr:latest" ]] || exit 49\n'
                'echo ai >> "$PDF_MAGIC_REVIEW_CHECKPOINT/ocr-calls"\n'
                'cp "${@: -2:1}" "${@: -1}"\n'
                'SH\n'
                'chmod +x "$1"\n'
            )
            (script.parent / "review.py").write_text(
                "from pathlib import Path\n"
                "import sys\n"
                "if sys.argv[1] == '--check-ollama':\n"
                "    assert sys.argv[2:] == []\n"
                "    sys.exit(0)\n"
                "assert sys.argv[4:] == ['--primary-extraction', '--extract-model', 'custom-ocr:latest', '--resume', '--extract-model', 'custom-ocr:latest', '--review-model', 'custom-review:latest']\n"
                "checkpoint = Path(sys.argv[3])\n"
                "if not checkpoint.exists():\n"
                "    checkpoint.write_text('{\"page\":1}\\n')\n"
                "    sys.exit(47)\n"
                "assert checkpoint.read_text() == '{\"page\":1}\\n'\n"
                "with checkpoint.open('a') as saved:\n"
                "    saved.write('{\"page\":2}\\n')\n"
            )
            env = {**os.environ, "PATH": str(commands) + os.pathsep + os.environ["PATH"],
                   "PDF_MAGIC_REVIEW_CHECKPOINT": str(checkpoint), "PDF_MAGIC_PERFORMANCE": "background",
                   "PDF_MAGIC_TEST_RENICE_LOG": str(directory / "renice-calls")}
            command = ["/bin/bash", str(script), str(source), str(output), "--force-ocr", "--ai-review",
                       "--extract-model", "custom-ocr:latest", "--review-model", "custom-review:latest"]
            first = subprocess.run(command, env=env, capture_output=True, text=True)
            self.assertEqual(first.returncode, 47, first.stderr)
            self.assertFalse(output.exists())
            self.assertEqual((checkpoint / "ai-ocr-v1.pdf").read_bytes(), source.read_bytes())

            second = subprocess.run(command, env=env, capture_output=True, text=True)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(output.with_suffix(".txt").read_text(), "content\n")
            self.assertIn("Recognized word tokens: 1", second.stdout)
            self.assertEqual((directory / "renice-calls").read_text(), "renice\nrenice\n")
            self.assertEqual((checkpoint / "ocr-calls").read_text(), "ai\n")
            self.assertEqual(output.with_suffix(".review.jsonl").read_text(), '{"page":1}\n{"page":2}\n')
            self.assertEqual(source.read_bytes(), b"%PDF-1.7\noriginal")

    def test_python3_on_path_with_pikepdf_can_start_ocr(self):
        """A bare executable name is valid even when ./python3 does not exist."""
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            commands = directory / "bin"
            commands.mkdir()
            pdf = directory / "source.pdf"
            pdf.write_bytes(b"%PDF-1.7\n")
            python3 = commands / "python3"
            python3.write_text(
                "#!/bin/bash\n"
                'if [[ "${1:-}" == "-c" && "${2:-}" == "import pikepdf" ]]; then exit 0; fi\n'
                f'exec {shlex.quote(sys.executable)} "$@"\n'
            )
            python3.chmod(0o755)
            qpdf = commands / "qpdf"
            qpdf.write_text("#!/bin/bash\necho 1\n")
            qpdf.chmod(0o755)
            ocrmypdf = commands / "ocrmypdf"
            ocrmypdf.write_text(
                "#!/bin/bash\n"
                'echo "REACHED_OCR_COMMAND" >&2\n'
                "exit 47\n"
            )
            ocrmypdf.chmod(0o755)
            environment = {**os.environ, "PATH": str(commands) + os.pathsep + os.environ["PATH"]}
            result = subprocess.run(
                ["/bin/bash", str(SCRIPT), str(pdf), str(directory / "output.pdf"), "--force-ocr"],
                env=environment, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 47, result.stderr)
            self.assertIn("REACHED_OCR_COMMAND", result.stderr)
            self.assertNotIn("Unable to find the Python environment", result.stderr)


    def test_project_venv_wins_over_python_on_path(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            script = directory / "ocr" / "scan.sh"
            script.parent.mkdir()
            script.write_bytes(SCRIPT.read_bytes())
            (script.parent / "tag.py").write_text("# placeholder\n")
            venv = directory / ".venv" / "bin"
            venv.mkdir(parents=True)
            venv_python = venv / "python"
            venv_python.write_text(
                "#!/bin/bash\n"
                'if [[ "${1:-}" == "-c" ]]; then touch "$PDF_MAGIC_TEST_VENV_MARKER"; exit 0; fi\n'
                "exit 83\n"
            )
            venv_python.chmod(0o755)
            commands = directory / "bin"
            commands.mkdir()
            for name, code in {
                "qpdf": "#!/bin/bash\necho 1\n",
                "ocrmypdf": '#!/bin/bash\necho "REACHED_OCR" >&2\nexit 47\n',
                "python3": '#!/bin/bash\ntouch "$PDF_MAGIC_TEST_SYSTEM_MARKER"\nexit 0\n',
            }.items():
                executable = commands / name
                executable.write_text(code)
                executable.chmod(0o755)
            pdf = directory / "scan.pdf"
            pdf.write_bytes(b"%PDF-1.7\n")
            env = {
                **os.environ, "PATH": str(commands) + os.pathsep + os.environ["PATH"],
                "PDF_MAGIC_TEST_VENV_MARKER": str(directory / "venv-selected"),
                "PDF_MAGIC_TEST_SYSTEM_MARKER": str(directory / "system-selected"),
            }
            result = subprocess.run(
                ["/bin/bash", str(script), str(pdf), str(directory / "enhanced.pdf")],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 47, result.stderr)
            self.assertTrue((directory / "venv-selected").exists())
            self.assertFalse((directory / "system-selected").exists())

    def test_incomplete_project_venv_fails_without_falling_back_to_system_python(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            script = directory / "ocr" / "scan.sh"
            script.parent.mkdir()
            script.write_bytes(SCRIPT.read_bytes())
            (script.parent / "tag.py").write_text("# placeholder\n")
            venv = directory / ".venv" / "bin"
            venv.mkdir(parents=True)
            executable = venv / "python"
            executable.write_text("#!/bin/bash\nexit 1\n")
            executable.chmod(0o755)
            commands = directory / "bin"
            commands.mkdir()
            for name in ("qpdf", "ocrmypdf", "python3"):
                shim = commands / name
                shim.write_text("#!/bin/bash\nexit 0\n")
                shim.chmod(0o755)
            pdf = directory / "scan.pdf"
            pdf.write_bytes(b"%PDF-1.7\n")
            env = {**os.environ, "PATH": str(commands) + os.pathsep + os.environ["PATH"]}
            result = subprocess.run(
                ["/bin/bash", str(script), str(pdf)],
                env=env, capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("setup/python.sh", result.stderr)

if __name__ == "__main__":
    unittest.main()
