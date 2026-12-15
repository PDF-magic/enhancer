# Native dependency security

The repository does not vendor native executables or shared libraries. CI checks
tracked files, scans ordinary dependency wheels before installation, and checks
the installed environment with ClamAV and pip-audit. The scheduled and manual
AI job also scans the installed PaddleOCR environment. AI setup currently
installs packages before scanning; this is not a pre-execution guarantee.

Native-library hashes are compared to installed wheel RECORD metadata. This
detects changed bytes relative to that metadata, not a malicious upstream
package or an attacker who changes both files and metadata. Dependency
resolution is not yet fully locked to independently reviewed hashes.
ClamAV uses current signatures and configured size/recursion limits; a clean
result is not a proof of safety. CI does not scan your local machine, Homebrew,
Ollama binaries or model downloads.

If antivirus flags a file, keep it quarantined and record the path, detection
name, and SHA-256 (if safely accessible). Do not exclude the repository or
restore a file solely because CI passes. On macOS, use
`shasum -a 256 /path/to/file` for a file that is safely accessible without
restoring it. Report the package/version and OS along with the detection.
