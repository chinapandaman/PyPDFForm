#!/bin/bash
set -e

mkdir -p temp
git config --global --add safe.directory /pypdfform
find /pypdfform/scripts -type f -name "*.sh" -print0 | xargs -0 dos2unix -q
export PYPDFFORM_ENV=container

echo "PS1='\[\e[34m\]Enter \[\e[38;5;220m\]?\[\e[34m\] for commands > \[\e[0m\]'" >> ~/.bashrc
echo "alias ?='cat ~/.container_docs.txt'" >> ~/.bashrc

echo "alias benchmark='make benchmark'" >> ~/.bashrc
echo "alias clean='make clean-temp'" >> ~/.bashrc
# A function rather than an alias, so make variables such as BEFORE=v7.2.0 can
# follow it. A restarted container keeps the alias from an older entrypoint,
# which would break the definition and the rest of ~/.bashrc.
cat << "EOF" >> ~/.bashrc
unalias compare 2> /dev/null
compare() {
  (
    # What make serve-files runs in the container, started directly so that $!
    # is the server and nothing else in the caller's process group is stopped.
    python -m http.server --directory . > /dev/null 2>&1 &
    server=$!
    # The server ignores SIGINT as a background job, so Ctrl-C stops it here.
    trap 'kill "$server" 2> /dev/null; wait "$server"; exit 130' SIGINT
    make compare-pdf-diffs "$@"
    status=$?
    if [ "$status" -ne 0 ]; then
      kill "$server" 2> /dev/null
      wait "$server"
      exit "$status"
    fi
    echo "Finished comparing."
    # Serves the files until Ctrl-C. The server exits at once when another one
    # already has port 8000, and that isn't a failure of the comparison.
    wait "$server"
    exit 0
  )
}
EOF
echo "alias corpus='make corpus'" >> ~/.bashrc
echo "alias coverage='make coverage-all'" >> ~/.bashrc
echo "alias docs='make serve-docs'" >> ~/.bashrc
echo "alias format='make format-code'" >> ~/.bashrc
echo "alias linting='make linting'" >> ~/.bashrc
echo "alias server='make serve-files'" >> ~/.bashrc
echo "alias test='make test-all'" >> ~/.bashrc
echo "alias update='make generate-new-pdf-samples'" >> ~/.bashrc
echo "alias viewers='make viewers'" >> ~/.bashrc

cat << "EOF" > ~/.container_docs.txt

[38;5;220m /$$$$$$$            /$$$$$$$  /$$$$$$$  /$$$$$$$$[34m /$$$$$$$$                               [0m
[38;5;220m| $$__  $$          | $$__  $$| $$__  $$| $$_____/[34m| $$_____/                               [0m
[38;5;220m| $$  \ $$ /$$   /$$| $$  \ $$| $$  \ $$| $$      [34m| $$     /$$$$$$   /$$$$$$  /$$$$$$/$$$$ [0m
[38;5;220m| $$$$$$$/| $$  | $$| $$$$$$$/| $$  | $$| $$$$$   [34m| $$$$$ /$$__  $$ /$$__  $$| $$_  $$_  $$[0m
[38;5;220m| $$____/ | $$  | $$| $$____/ | $$  | $$| $$__/   [34m| $$__/| $$  \ $$| $$  \__/| $$ \ $$ \ $$[0m
[38;5;220m| $$      | $$  | $$| $$      | $$  | $$| $$      [34m| $$   | $$  | $$| $$      | $$ | $$ | $$[0m
[38;5;220m| $$      |  $$$$$$$| $$      | $$$$$$$/| $$      [34m| $$   |  $$$$$$/| $$      | $$ | $$ | $$[0m
[38;5;220m|__/       \____  $$|__/      |_______/ |__/      [34m|__/    \______/ |__/      |__/ |__/ |__/[0m
[38;5;220m           /$$  | $$                              [34m                                         [0m
[38;5;220m          |  $$$$$$/                              [34m                                         [0m
[38;5;220m           \______/                               [34m                                         [0m

Welcome to the PyPDFForm development container!

| Command   | Usage                                                       | Documentation                                                                       |
-----------------------------------------------------------------------------------------------------------------------------------------------------------------
| benchmark | Measure the time and memory of complete workflows.          | https://chinapandaman.github.io/PyPDFForm/latest/dev_benchmark/#run-the-benchmarks  |
| clean     | Remove temporary PDFs, PNGs, comparisons and viewer runs.   | N/A                                                                                 |
| compare   | Compare expected PDFs with new output or between revisions. | https://chinapandaman.github.io/PyPDFForm/latest/dev_test/#expected-pdf-environment |
| corpus    | Build the corpus samples and update corpus.json.            | https://chinapandaman.github.io/PyPDFForm/latest/dev_test/#corpus                   |
| coverage  | Run all tests and generate HTML coverage reports.           | https://chinapandaman.github.io/PyPDFForm/latest/dev_test/#generate-coverage-report |
| docs      | Host the documentation site locally.                        | https://chinapandaman.github.io/PyPDFForm/latest/dev_doc/                           |
| format    | Format the code with ruff.                                  | N/A                                                                                 |
| linting   | Run all linters on the code.                                | https://chinapandaman.github.io/PyPDFForm/latest/dev_changes/#code-changes          |
| pypdfform | Run the PyPDFForm CLI.                                      | https://chinapandaman.github.io/PyPDFForm/latest/basic/                             |
| server    | Start an HTTP file server from the root of the code.        | N/A                                                                                 |
| test      | Run all tests and enforce 100% coverage.                    | https://chinapandaman.github.io/PyPDFForm/latest/dev_test/                          |
| update    | Regenerate the expected PDFs after changing the code.       | https://chinapandaman.github.io/PyPDFForm/latest/dev_test/#expected-pdf-environment |
| viewers   | Repeat the checks of the viewer and renderer matrix.        | https://chinapandaman.github.io/PyPDFForm/latest/dev_test/#checking-viewers         |

EOF

cat ~/.container_docs.txt

exec "$@"
