#!/usr/bin/env bash
set -euo pipefail
ROOT="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
HTML="$ROOT/ui.html"

for argument in "$@"; do
  case "$argument" in
    --external|--external-companion)
      printf 'Use pre-ext.sh to launch external mode.\n' >&2
      exit 2
      ;;
  esac
done

if [[ ! -f "$HTML" || ! -r "$HTML" ]]; then
  printf 'ui.html is missing or unreadable: %s\n' "$HTML" >&2
  exit 1
fi

if [[ -n "${BROWSER:-}" ]]; then
  read -r -a browser_command <<< "$BROWSER"
elif command -v xdg-open >/dev/null 2>&1; then
  browser_command=(xdg-open)
elif command -v firefox >/dev/null 2>&1; then
  browser_command=(firefox)
elif command -v google-chrome >/dev/null 2>&1; then
  browser_command=(google-chrome)
elif command -v chromium >/dev/null 2>&1; then
  browser_command=(chromium)
else
  printf 'No browser launcher found. Set BROWSER to your browser command.\n' >&2
  exit 127
fi

if [[ ${#browser_command[@]} -eq 0 ]]; then
  printf 'BROWSER is set but empty.\n' >&2
  exit 127
fi

url="$HTML"
if command -v python3 >/dev/null 2>&1; then
  url="$(python3 -c 'import pathlib,sys; print(pathlib.Path(sys.argv[1]).resolve().as_uri())' "$HTML")"
fi

cd -- "$ROOT"
exec "${browser_command[@]}" "$url" "$@"
