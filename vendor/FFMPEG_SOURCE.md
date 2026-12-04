# FFmpeg 0.1.4 source set and build provenance

This document describes the FFmpeg/ffprobe shipped with VideoDownloader (unchanged since 0.1.4). It is not an installer and does not run any upstream code.

## Exact inputs

- Binary release: BtbN/FFmpeg-Builds `autobuild-2026-10-30-13-01`, `ffmpeg-n9.0.2-39-g7adfbe40dc-win64-gpl-9.0.zip`, SHA-256 `113db3f60d38c7f8270ea305a6742d252a780b55935810e2af6159aa175cecf3`.
- FFmpeg source commit: `7adfbe40dcde598f93a6963d2f7b22cd75202ccc`.
- Build recipe commit: `5031c6f1082414e53688d39e521849905071070d`. The archived tree includes variants, patches, Dockerfile generators and stage/download scripts.
- CI run: https://github.com/BtbN/FFmpeg-Builds/actions/runs/41053493863 . Target image job `124057305820`, FFmpeg job `124062000627`.
- Produced and consumed target image: `ghcr.io/btbn/ffmpeg-builds/win64-gpl-9.0@sha256:f5d2004dc8f0b8390042b8b7454c4aa99a84a945559b2ddd089fd5c071eef0b7`.
- Compiler base image recorded by that job: `ghcr.io/btbn/ffmpeg-builds/base-win64@sha256:447d356697ee5fd6bcf9755e62701fd36ed25ec3a33d4c67a199ad146e990b76`.
- Source download-cache artifact `12975618048`, SHA-256 `a5e640edd1376dade184fd8dcbd77ebf9e50f0f79bcd9bcba7ed8ac6d28ac87d`. We retain the 98 exact dependency source archives referenced by the image build, including librsvg's vendored dependencies. The source release therefore does not depend on that CI artifact remaining available.

`source-manifest.json` records the content SHA-256 of every retained archive. The hash embedded in each upstream cache filename is a recipe key, not a file-content checksum. Original public logs and cache metadata are included under `sources/provenance` in the source ZIP parts.

## rav1e dependency resolution

The original rav1e source lock contains 273 registry crates. The original uncached build (run `40871264069`, job `123535205184`, stage 75) updated only these packages: cc 1.2.26 → 1.10.0, added find-msvc-tools 0.1.15 and shlex 2.0.1. Its libc 0.2.172 and jobserver 0.1.33 remain unchanged. All three additional crate archives are retained with crates.io index checksums, in addition to the original lock's archives. All 122 observed compiled package/version pairs are covered by these sources or the rav1e workspace itself.

The original and current logs export the same rav1e result layer `sha256:f05201422eaa13407fef88e9ef47903179b452b941956cd3cd9c5566d7250749`. Its verified contents include the updated crate manifests and `librav1e.a` (SHA-256 `29d3b03f6eb4c0ad7b24c8c2913942e958ff4b6d2853af472f5c260dbf6d2d56`). The current run's cache config digest is `0a22f5e55596f8b2740f36f4eef58bd43ea43a2750853f7906b18078b201e444`; record 1031 points to layer 297, the same result layer. Detailed source coverage and cache relationships are in `sources/rav1e-compiled-sources.json`.

Dependency source correspondence was checked against the original uncached build log and preserved BuildKit cache evidence. This is not a claim to have cryptographically proved every intermediate copy or performed a byte-identical rebuild.

## Rebuild guidance

Use a separate disposable Linux/Docker build directory with the upstream project's documented toolchain. No Docker, compiler or global toolchain was installed during this preparation.

1. Unpack the exact FFmpeg-Builds archive. Copy every `sources/ffmpeg-dependencies/*.tar.xz` archive into its `.cache/downloads/` directory without renaming it. The build scripts mount these files directly; they contain the exact fetched source and submodules.
2. Pin the base image used by `generate.sh` to the compiler-base digest above, rather than its moving `latest` tag. Use the `win64 gpl 9.0` variant. Consult that tree's README, `generate.sh`, `util/run_stage.sh`, `variants/win64-gpl.sh` and `addins/9.0.sh` for the original build configuration.
3. Preserve the original rav1e Cargo.lock as source evidence. To recreate the observed update, replace its unbounded `cargo update cc` build step with `cargo update -p cc --precise 1.10.0`, followed by `cargo update -p find-msvc-tools --precise 0.1.15` and `cargo update -p shlex@2 --precise 2.0.1`. Confirm no other package changes against `rav1e-build-updates.json` and the original lock before compiling. The exact `.crate` archives are supplied; Cargo may otherwise fetch the same versions from crates.io. Do not substitute today's latest resolution. Build-only and test crates are included conservatively.
4. For the FFmpeg step, use the archived FFmpeg source commit instead of the moving `release/9.0` branch clone in `build.sh`. Run the original configure/make/install commands with the generated target image's environment and `--extra-version=20261030`. The complete configure arguments are preserved in `sources/provenance/ffmpeg-version.txt` and the original build log.
5. Alternatively, the recorded target image digest provides the original dependency/toolchain environment for rebuilding FFmpeg itself. Its continued registry availability is not a substitute for keeping the archived dependency sources and build scripts available.

Changing the build scripts for the pins above creates a local reproducibility adaptation; do not describe it as the unmodified upstream recipe. Compare versions, enabled flags and behavior after rebuilding. A source rebuild was not performed here; the redistributed upstream executable was hash-verified and exercised by the application's media regressions.

The source set includes original Git metadata and some test data inside upstream archives. These are upstream source artifacts, not the application author's personal repositories or downloads. Preserve the original license and patent notices. Some header-only/metadata-only licenses are separately reproduced under `vendor/licenses/FFmpeg-dependencies` and `vendor/licenses/FFmpeg-rav1e-crates`.
