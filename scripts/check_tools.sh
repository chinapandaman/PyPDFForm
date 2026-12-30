# Warns about system tools that some make targets run and that aren't on the
# path. They aren't Python packages, so contributors install them with their
# own package manager. The development container includes them.

missing=()

check_command() {
  if ! command -v "$1" > /dev/null 2>&1; then
    missing+=("  $1, part of $2: $3")
  fi
}

# scripts/open_pdf_diff.py runs ImageMagick as magick on macOS and as convert
# elsewhere.
if [[ "$OSTYPE" == darwin* ]]; then
  convert="magick"
else
  convert="convert"
fi

check_command pdftoppm Poppler "make compare-pdf-diffs, make benchmark, make viewers"
check_command pdftocairo Poppler "make viewers"
check_command pdfsig Poppler "make viewers"
check_command openssl "OpenSSL 3" "make viewers"
check_command "$convert" ImageMagick "make compare-pdf-diffs"
check_command compare ImageMagick "make compare-pdf-diffs"

if [ "${#missing[@]}" -gt 0 ]; then
  echo
  echo "Optional tools not found. Install them with your system's package manager to use these commands:"
  printf '%s\n' "${missing[@]}"
  echo "See https://chinapandaman.github.io/PyPDFForm/latest/dev_intro/#setup"
fi
