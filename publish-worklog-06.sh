#!/usr/bin/env bash
set -euo pipefail

release_source="$(cat release-source.txt)"
git merge-base --is-ancestor "$release_source" HEAD
tags=(v0.7.0 gui-codex-v0.4.0 dsh-v0.2.0 gui-opencode-v0.2.0)
for tag in "${tags[@]}"; do
  test "$(git rev-parse "$tag^{commit}")" = "$release_source"
  (cd "release-assets/$tag" && sha256sum --strict -c SHA256SUMS)
done

verify_dir="$(mktemp -d)"
trap 'rm -rf "$verify_dir"' EXIT
for tag in "${tags[@]}"; do
  assets="release-assets/$tag"
  if ! gh release view "$tag" --json isDraft >/dev/null 2>&1; then
    gh release create "$tag" --verify-tag --draft --title "workLog $tag" --notes-file "release-notes/$tag.md"
  fi
  if [[ "$(gh release view "$tag" --json isDraft --jq '.isDraft')" == true ]]; then
    uploaded="$(gh release view "$tag" --json assets --jq '.assets[].name')"
    for asset in "$assets"/*; do
      if ! grep -Fxq "${asset##*/}" <<< "$uploaded"; then
        gh release upload "$tag" "$asset"
      fi
    done
  fi
  gh release download "$tag" --pattern '*' --dir "$verify_dir/$tag"
  diff -r "$assets" "$verify_dir/$tag"
done

for tag in gui-codex-v0.4.0 dsh-v0.2.0 gui-opencode-v0.2.0 v0.7.0; do
  if [[ "$(gh release view "$tag" --json isDraft --jq '.isDraft')" == true ]]; then
    if [[ "$tag" == v0.7.0 ]]; then
      gh release edit "$tag" --verify-tag --draft=false --latest
    else
      gh release edit "$tag" --verify-tag --draft=false --latest=false
    fi
  fi
done
