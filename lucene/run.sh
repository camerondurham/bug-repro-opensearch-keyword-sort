#!/usr/bin/env bash
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
if [[ $# -lt 1 || $# -gt 2 || ( $# == 2 && ! "$2" =~ ^--(smoke|handoff|handoff-smoke)$ ) ]]; then
  echo "Usage: bash lucene/run.sh NEW_WORK_DIRECTORY [--smoke|--handoff|--handoff-smoke]" >&2
  exit 2
fi
for tool in javac java curl tar python3 sha256sum; do command -v "$tool" >/dev/null; done
javac -version | grep -E '^javac 25([. ]|$)' || { echo "Use JDK 25 on PATH." >&2; exit 2; }
java -version 2>&1 | grep 'version "25' >/dev/null
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))'
work=$1
shift
mkdir -p -- "$(dirname "$work")"
mkdir -- "$work"
cd -- "$work"
mkdir base tmp output
base=10c5ea05efd9292b41f92b7acbdc6c27da43c167
head=a4c88f2210c5109ef4b1a47b17e61737c9cb115f
file=lucene/core/src/java/org/apache/lucene/search/comparators/TermOrdValComparator.java
if [[ -n "${CACHE_DIR:-}" ]]; then
  cp "$CACHE_DIR/base.tgz" .
  cp "$CACHE_DIR/TermOrdValComparator.java" tmp/
else
  curl -fsSL --retry 2 "https://codeload.github.com/apache/lucene/tar.gz/$base" -o base.tgz
  curl -fsSL --retry 2 "https://raw.githubusercontent.com/apache/lucene/$head/$file" -o tmp/TermOrdValComparator.java
fi
sha256sum -c - <<'CHECKSUMS'
87f052b53e0d13b1ac70225d197943ba50853ec91a75999e047a29cbb773c372  base.tgz
b7deef597d48926f553359f9c09cab521b12cf0474000006b5ddcfd8bb89c443  tmp/TermOrdValComparator.java
CHECKSUMS
if [[ ${1:-} != --handoff* ]]; then
  {
    echo "Base $base"
    echo "Head $head"
    echo "JVM -Xms2g -Xmx2g -XX:ActiveProcessorCount=2 --enable-native-access=ALL-UNNAMED"
    uname -smr
    grep -m1 'model name' /proc/cpuinfo || true
    java -version
    javac -version
    python3 --version
    sha256sum base.tgz tmp/TermOrdValComparator.java
  } > output/environment.txt 2>&1
fi
tar -xzf base.tgz --strip-components=1 -C base
mkdir -p classes/core
find base/lucene/core/src/{java,java25} -name '*.java' ! -name module-info.java | sort > files
cp -R base/lucene/core/src/resources/* classes/core/
javac -encoding UTF-8 --add-modules jdk.incubator.vector -d classes/core @files
if [[ ${1:-} == --handoff* ]]; then
  exec python3 "$here/handoff/run.py" "$1"
fi
javac -cp classes/core -d classes/core "$here/Trial.java"
java -Xms2g -Xmx2g -XX:ActiveProcessorCount=2 -cp classes/core Trial indexes build > output/layout.csv
diff -u "$here/evidence/run-1/layout.csv" output/layout.csv
python3 "$here/bench.py" "$@"
if [[ $# == 0 ]]; then
  python3 "$here/replay.py" output | tee output/summary.md
else
  echo 'Smoke test only. Discard timings.'
fi
