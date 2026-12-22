if [ "$PYPDFFORM_ENV" != "container" ]; then
  source "./venv/bin/activate"
fi

# Optional git revisions, such as release tags. With BEFORE, the PDFs in BEFORE
# are compared with those in AFTER, or in the working tree without AFTER, and
# no tests run. Without either, regenerated PDFs are compared with the expected
# PDFs in the working tree.
BEFORE="$1"
AFTER="$2"

if [ -z "$BEFORE" ] && [ -n "$AFTER" ]; then
  echo "AFTER needs BEFORE." >&2
  exit 2
fi

resolve_revision() {
  if ! git rev-parse --verify --quiet "$1^{commit}"; then
    echo "Not a git revision: $1" >&2
    return 1
  fi
}

if [ -n "$BEFORE" ]; then
  BEFORE_COMMIT=$(resolve_revision "$BEFORE") || exit 2
fi

if [ -n "$AFTER" ]; then
  AFTER_COMMIT=$(resolve_revision "$AFTER") || exit 2
fi

# Regenerated PDFs and PDFs from git revisions are written here, so the working
# tree and the index are never modified.
ARTIFACTS="./temp/pdf_diffs"
SEPARATOR="==============="

rm -rf "$ARTIFACTS"
mkdir -p "$ARTIFACTS"
echo "Comparison artifacts: $ARTIFACTS"

# Each comparison shows BEFORE_FILES[i] next to AFTER_FILES[i].
BEFORE_FILES=()
AFTER_FILES=()

show_comparisons() {
  local total=${#BEFORE_FILES[@]}
  local i

  for ((i = 0; i < total; i++)); do
    printf '%s\n%s/%s\n%s\n' "$SEPARATOR" "$((i + 1))" "$total" "$SEPARATOR"
    python ./scripts/open_pdf_diff.py "${BEFORE_FILES[$i]}" "${AFTER_FILES[$i]}" "$ARTIFACTS"
    read -p "Press any key to continue..."$'\n' -n1 -s -r
    rm -f "$ARTIFACTS"/*.png
  done
}

print_paths() {
  local label="$1"
  shift
  echo "$label PDFs, not opened: $#"
  if [ "$#" -gt 0 ]; then
    printf '  %s\n' "$@"
  fi
}

write_blob() {
  mkdir -p "$(dirname "$2")" && git cat-file blob "$1" > "$2"
}

compare_revisions() {
  local before_dir="$ARTIFACTS/before"
  local after_dir="$ARTIFACTS/after"
  local changes="$ARTIFACTS/changes"
  local new_paths="$ARTIFACTS/new_paths"
  local tracked="$ARTIFACTS/tracked"
  local index=""
  local revisions=("$BEFORE_COMMIT")
  local added=()
  local deleted=()
  local meta old_blob new_blob status path new_path

  echo "Comparing PDFs in $BEFORE with ${AFTER:-the working tree}"

  if [ -n "$AFTER_COMMIT" ]; then
    revisions+=("$AFTER_COMMIT")
  else
    # Git compares the working tree only at the paths in the index, so the
    # repository's index is left alone and a temporary one is used. It holds
    # the paths in BEFORE and, as intent-to-add, the PDFs on disk that the
    # repository's index tracks, even if an ignore rule matches them, and the
    # untracked PDFs that no ignore rule matches. Adding a path that is already
    # there changes nothing. So git pairs renames that aren't staged, and
    # compares a path removed from the index with its old version.
    git ls-files -z --others --exclude-standard -- '*.pdf' > "$new_paths" || return 1
    git ls-files -z -- '*.pdf' > "$tracked" || return 1
    while IFS= read -r -d '' path; do
      if [ -e "$path" ]; then
        printf '%s\0' "$path"
      fi
    done < "$tracked" >> "$new_paths"

    index="$PWD/${ARTIFACTS#./}/index"
    export GIT_INDEX_FILE="$index"
    git read-tree "$BEFORE_COMMIT" || return 1
    if [ -s "$new_paths" ]; then
      git --literal-pathspecs add --intent-to-add --force \
        --pathspec-from-file="$new_paths" --pathspec-file-nul || return 1
    fi
  fi

  git diff --raw -z --no-abbrev -M "${revisions[@]}" -- '*.pdf' > "$changes" || return 1

  if [ -n "$index" ]; then
    unset GIT_INDEX_FILE
    rm -f "$index" "$new_paths" "$tracked"
  fi

  # Each entry is ":<old mode> <new mode> <old blob> <new blob> <status>",
  # then the path, then the new path for a rename.
  while IFS= read -r -d '' meta; do
    set -- $meta
    old_blob="$3"
    new_blob="$4"
    status="$5"
    IFS= read -r -d '' path
    new_path="$path"
    case "$status" in
      R* | C*) IFS= read -r -d '' new_path ;;
    esac

    case "$status" in
      A | C*) added+=("$new_path") ;;
      D) deleted+=("$path") ;;
      *)
        # Git doesn't hash files in the working tree for its raw output.
        if [ -z "$AFTER_COMMIT" ]; then
          new_blob=$(git hash-object -- "$new_path") || return 1
        fi
        # A rename or mode change with the same bytes isn't shown.
        if [ "$old_blob" = "$new_blob" ]; then
          continue
        fi
        write_blob "$old_blob" "$before_dir/$path" || return 1
        BEFORE_FILES+=("$before_dir/$path")
        if [ -n "$AFTER_COMMIT" ]; then
          write_blob "$new_blob" "$after_dir/$new_path" || return 1
          AFTER_FILES+=("$after_dir/$new_path")
        else
          AFTER_FILES+=("$new_path")
        fi
        ;;
    esac
  done < "$changes"

  rm -f "$changes"

  show_comparisons

  echo "Changed PDFs: ${#BEFORE_FILES[@]}"
  if [ "${#BEFORE_FILES[@]}" -gt 0 ]; then
    echo "Versions in $BEFORE: $before_dir"
    if [ -n "$AFTER_COMMIT" ]; then
      echo "Versions in $AFTER: $after_dir"
    fi
  fi
  print_paths "Added" "${added[@]}"
  print_paths "Deleted" "${deleted[@]}"
}

if [ -n "$BEFORE" ]; then
  if ! compare_revisions; then
    echo "Comparing git revisions failed. Comparison artifacts: $ARTIFACTS" >&2
    exit 1
  fi
  exit 0
fi

GENERATED="$ARTIFACTS/after"
mkdir -p "$GENERATED"

PYTHONPATH=. pytest -n auto -m 'snapshot and not cli_test' --regenerate=1 --regenerate-dir="$GENERATED"
STATUS=$?

# pytest exits with 1 when tests fail, which is expected for changed PDFs. It
# exits with 4 when two tests own the same expected PDF, since the one written
# last would hide the other.
if [ "$STATUS" -gt 1 ]; then
  echo "PDF generation failed with exit status $STATUS. Comparison artifacts: $ARTIFACTS" >&2
  exit "$STATUS"
fi

# A test that compares with another test's expected PDF writes its differing
# version as same_as/<test>/<expected PDF>, so it doesn't replace the owner's.
# <test> has no slash, and the owners' versions are under pdf_samples/ or docs/.
expected_pdf() {
  case "$1" in
    same_as/*)
      local rest="${1#same_as/}"
      echo "${rest#*/}"
      ;;
    *) echo "$1" ;;
  esac
}

for f in $(cd "$GENERATED" && find . -type f | sort); do
  f="${f#./}"
  if cmp -s "$GENERATED/$f" "./$(expected_pdf "$f")"; then
    rm -f "$GENERATED/$f"
  else
    BEFORE_FILES+=("$(expected_pdf "$f")")
    AFTER_FILES+=("$GENERATED/$f")
  fi
done

find "$GENERATED" -mindepth 1 -type d -empty -delete

TOTAL=${#BEFORE_FILES[@]}

show_comparisons

echo "Changed PDFs: $TOTAL. Regenerated versions: $GENERATED"

if [ "$STATUS" -eq 1 ] && [ "$TOTAL" -eq 0 ]; then
  echo "Tests failed, but no regenerated PDF differs from its expected PDF. See the failures above." >&2
  exit 1
fi
