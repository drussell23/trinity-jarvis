#!/usr/bin/env bash
# Read-only check for the LiteLLM and Telnyx PyPI compromises (March and 21 Oct 2026).
#
#   bash audit_litellm_compromise.sh              scan this machine
#   sudo bash audit_litellm_compromise.sh         also read other users' homes
#   AUDIT_ROOTS="/a /b" bash audit_litellm_...    scan only these paths
#   AUDIT_WINDOWS=1 bash audit_litellm_...        from WSL, also scan /mnt/c/Users
#   AUDIT_DOCKER=0 bash audit_litellm_...         skip the slow look inside images
#
# NEVER STARTS PYTHON, AND DOES NOT RUN PIP. On an affected machine a planted .pth
# file runs on any Python start, so `pip list` would execute the malware. Use only
# shell tools here. Prints paths and names, never file contents or secrets.
#
# Exit: 0 nothing found, 1 indicators found, 2 nothing found but the scan was partial.
# Finding nothing does not prove a machine is clean: both advisories say so.
#
# Indicators: docs.litellm.ai/blog/security-incident-oct-21-2026 and
# securitylabs.datadoghq.com/articles/litellm-compromised-pypi-teampcp-supply-chain-campaign
set -u

BAD_DISTS='litellm-1.82.7 litellm-1.82.8 litellm-1.107.0 telnyx-4.87.1 telnyx-4.87.2'
BAD_IMAGE_DIGESTS='1bbcb1443bc9 c00f9d92c427 7b00e91cd2fe'
BAD_IPS='83.142.209.203 83.142.209.11 46.151.182.203'
BAD_FILES='/tmp/remote_code_loader.lock /tmp/pglog /tmp/.pg_state'
BAD_HOME_FILES='.config/sysmon/sysmon.py .config/systemd/user/sysmon.service'

found=0
partial=0
hit() { found=$((found + 1)); printf 'FOUND   %s\n' "$*"; }
info() { printf 'info    %s\n' "$*"; }
gap() { partial=1; printf 'PARTIAL %s\n' "$*"; }

echo "LiteLLM / Telnyx compromise audit, $(date -u +%Y-%m-%dT%H:%M:%SZ), $(uname -sr), user $(id -un)"

roots=${AUDIT_ROOTS:-"$HOME /home /root /opt /srv /usr/local /usr/lib /usr/lib64 /var/lib/python /Library/Frameworks/Python.framework"}
[ "${AUDIT_WINDOWS:-0}" = 1 ] && roots="$roots /mnt/c/Users"
scan_roots=""
for root in $roots; do
  [ -e "$root" ] || continue
  if [ -r "$root" ]; then scan_roots="$scan_roots $root"; else gap "cannot read $root (run with sudo)"; fi
done
info "scanning:$scan_roots"
[ -n "${scan_roots}" ] || gap "no scan roots exist"

results=$(mktemp) || exit 2
trap 'rm -f "$results"' EXIT
# shellcheck disable=SC2086
find $scan_roots \( -name node_modules -o -name .git -o -name .Trash \) -prune -o \( \
    -iname 'litellm-*.dist-info' -o -iname 'litellm-*.egg-info' -o \
    -iname 'telnyx-*.dist-info' -o -iname 'telnyx-*.egg-info' -o \
    -name 'litellm_init.pth' -o -name 'cook.pth' -o -name 'cook.pyc' -o -name 'cook.cpython-*.pyc' -o \
    -path '*/site-packages/cook.py' -o -path '*/site-packages/sitecustomize.py' -o \
    -path '*/site-packages/__pycache__/sitecustomize*.pyc' \
  \) -print >"$results" 2>/dev/null
[ $? -eq 0 ] || gap "find could not read some directories (run with sudo for full coverage)"

installs=0
while IFS= read -r path; do
  [ -n "$path" ] || continue
  name=$(basename "$path")
  case "$name" in
    litellm-*-info|telnyx-*-info)
      installs=$((installs + 1))
      dist=$(printf '%s' "$name" | sed -E 's/\.(dist|egg)-info$//; s/-py[0-9.]+$//' | tr 'A-Z' 'a-z')
      bad=0
      for version in $BAD_DISTS; do [ "$dist" = "$version" ] && bad=1; done
      if [ "$bad" = 1 ]; then hit "compromised version installed: $path"; else info "other version, not on the list: $path"; fi
      ;;
    litellm_init.pth|cook.pth|cook.py|cook.pyc|cook.cpython-*.pyc) hit "malicious file name: $path" ;;
    sitecustomize*) hit "sitecustomize in site-packages (rarely legitimate, inspect by hand): $path" ;;
  esac
done <"$results"
info "litellm or telnyx installs seen: $installs"

for file in $BAD_FILES; do [ -e "$file" ] && hit "indicator file: $file"; done
homes="$HOME"
for dir in /home/* /root /Users/*; do [ -r "$dir" ] && homes="$homes $dir"; done
for home in $(printf '%s\n' $homes | sort -u); do
  for file in $BAD_HOME_FILES; do [ -e "$home/$file" ] && hit "persistence file: $home/$file"; done
done
if command -v systemctl >/dev/null 2>&1; then
  systemctl --user list-unit-files 2>/dev/null | grep -q '^sysmon\.service' && hit "user systemd unit: sysmon.service"
  systemctl list-unit-files 2>/dev/null | grep -q '^sysmon\.service' && hit "system unit: sysmon.service (a real tool also uses this name; inspect it)"
fi

# Declared in a requirements or lock file, at any depth, including pins of the bad versions.
# shellcheck disable=SC2086
find $scan_roots \( -name node_modules -o -name .git \) -prune -o -type f \( \
    -name 'requirements*.txt' -o -name 'uv.lock' -o -name 'poetry.lock' -o \
    -name 'Pipfile.lock' -o -name 'pdm.lock' -o -name 'pyproject.toml' \) -print 2>/dev/null |
  while IFS= read -r file; do
    if grep -qE '(litellm|telnyx)[^0-9A-Za-z]{1,8}(1\.82\.[78]|1\.107\.0|4\.87\.[12])\b' "$file" 2>/dev/null; then
      printf 'FOUND   compromised version named in: %s\n' "$file"
    elif grep -qiE '^[[:space:]"]*(name = "|)(litellm|telnyx)\b' "$file" 2>/dev/null; then
      printf 'info    declared, version not flagged: %s\n' "$file"
    fi
  done >"$results.locks"
if [ -s "$results.locks" ]; then
  cat "$results.locks"
  grep -c '^FOUND' "$results.locks" >/dev/null && found=$((found + $(grep -c '^FOUND' "$results.locks")))
fi
rm -f "$results.locks"

# Caches record what was downloaded, so a removed install can still show. uv keeps
# readable names. pip hashes them, so read only its small metadata files: searching
# the wheels themselves takes hours on a large cache.
for cache in "$HOME/.cache/uv" "$HOME/.cache/pip" "$HOME/Library/Caches/pip" "$HOME/Library/Caches/uv"; do
  [ -d "$cache" ] || continue
  find "$cache" \( -name 'litellm-1.82.[78]*' -o -name 'litellm-1.107.0*' -o -name 'telnyx-4.87.[12]*' \) 2>/dev/null | head -5 |
    while IFS= read -r file; do printf 'FOUND   download recorded in cache: %s\n' "$file"; done >"$results.cache"
  find "$cache" -type f -size -64k -exec grep -laE '(litellm|telnyx)-(1\.82\.[78]|1\.107\.0|4\.87\.[12])[-.]' {} + 2>/dev/null | head -5 |
    while IFS= read -r file; do printf 'FOUND   download recorded in cache: %s\n' "$file"; done >>"$results.cache"
  if [ -s "$results.cache" ]; then
    cat "$results.cache"
    found=$((found + $(wc -l <"$results.cache")))
  fi
  rm -f "$results.cache"
done

if command -v ss >/dev/null 2>&1; then conns=$(ss -tn 2>/dev/null)
elif command -v netstat >/dev/null 2>&1; then conns=$(netstat -an 2>/dev/null)
else conns=""; gap "no ss or netstat, so live connections were not checked"; fi
for ip in $BAD_IPS; do printf '%s' "$conns" | grep -q "$ip" && hit "live connection to known campaign address $ip"; done

if [ "${AUDIT_DOCKER:-1}" = 0 ]; then
  gap "docker images skipped by AUDIT_DOCKER=0"
elif command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  images=$(docker image ls --digests --format '{{.Repository}}:{{.Tag}} {{.Digest}} {{.ID}}' 2>/dev/null)
  for digest in $BAD_IMAGE_DIGESTS; do
    printf '%s\n' "$images" | grep -q "sha256:$digest" && hit "compromised LiteLLM image digest $digest"
  done
  # Look inside each image once, with `find` as the entrypoint. No Python, network or mounts.
  printf '%s\n' "$images" | sort -u -k3,3 | while read -r ref _ id; do
    [ -n "${id:-}" ] || continue
    inside=$(docker run --rm --network none --user 0 --entrypoint find "$id" / -xdev \( \
        -iname 'litellm-*-info' -o -iname 'telnyx-*-info' -o -name 'litellm_init.pth' -o -name 'cook.pth' \
      \) 2>/dev/null)
    status=$?
    # find exits non-zero on an unreadable path but still printed what it saw. No
    # output and a failure means the image has no find, or could not start.
    if [ "$status" -ne 0 ] && [ -z "$inside" ]; then
      printf 'PARTIAL could not look inside image %s (exit %s)\n' "$ref" "$status"
      continue
    fi
    for path in $inside; do
      bad=info
      for version in $BAD_DISTS; do case "$path" in */"$version".*) bad=FOUND ;; esac; done
      case "$path" in */litellm_init.pth|*/cook.pth) bad=FOUND ;; esac
      printf '%-7s image %s: %s\n' "$bad" "$ref" "$path"
    done
  done >"$results.images"
  if [ -s "$results.images" ]; then
    cat "$results.images"
    found=$((found + $(grep -c '^FOUND' "$results.images")))
    grep -q '^PARTIAL' "$results.images" && partial=1
  fi
  rm -f "$results.images"
else
  gap "docker is absent or not running, so images were not checked"
fi

echo "---"
if [ "$found" -gt 0 ]; then
  echo "RESULT: $found indicator(s). Do NOT run pip or Python on this machine yet."
  echo "Treat every credential it could reach as stolen, and rebuild rather than revert."
  exit 1
fi
if [ "$partial" = 1 ]; then
  echo "RESULT: nothing found, but the scan was PARTIAL. See the lines above."
  exit 2
fi
echo "RESULT: nothing found. This does not prove the machine is clean."
exit 0
