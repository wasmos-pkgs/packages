#!/bin/sh
# run.sh RunTest <test number> | RunGrepTest
#
# Runs one of PCRE2's test scripts against the pcre2 package, in a directory of its own under
# /tmp: the scripts write their output files to the current directory. Exits with the
# script's status.
here=/usr/share/pcre2-tests
work=/tmp/pcre2-tests.$$
script=$1
shift
mkdir -p "$work" || exit 2
cd "$work" || exit 2
export srcdir="$here" pcre2test=/usr/bin/pcre2test pcre2grep=/usr/bin/pcre2grep
sh "$here/$script" "$@"
status=$?
cd /
rm -rf "$work"
exit $status
