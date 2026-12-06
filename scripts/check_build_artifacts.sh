#!/usr/bin/env bash

set -euo pipefail

BUILD_DIR="${1:-build}"

for doc in cf-conventions conformance; do
    for ext in html pdf; do
        file="${BUILD_DIR}/${doc}.${ext}"

        if [[ ! -s "$file" ]]; then
            echo "ERROR: Missing or empty artifact: $file" >&2
            exit 1
        fi

        case "$ext" in
            pdf)
                if [[ "$(head -c 5 "$file")" != '%PDF-' ]]; then
                    echo "ERROR: Invalid PDF header: $file" >&2
                    exit 1
                fi
                ;;
            html)
                if ! grep -qi '<!DOCTYPE html>' "$file"; then
                    echo "ERROR: Missing HTML doctype: $file" >&2
                    exit 1
                fi
                ;;
        esac

        echo "OK: $file ($(stat -c %s "$file") bytes)"
    done
done

echo "All four documentation artifacts validated."

