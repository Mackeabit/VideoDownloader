# Pinned Windows x64 runtimes

runtime-manifest.json pins official archive URLs, archive/member SHA-256 hashes and exact versions for Node, FFmpeg and ffprobe. Executables are ignored by Git. No sibling project, creator-specific PATH or global installation is required.

Run `python scripts/prepare_runtime.py --download` explicitly to obtain the three tools. Pinned upstream CI builds (FFmpeg autobuilds) are deleted after some weeks: restore the exact files from a previous release with `--import-from <release ZIP or folder>`, or add `mirror_urls` that serve the same archive. Verified tools are also kept by hash in the per-user build cache (`%LOCALAPPDATA%\VideoDownloaderApp-build`, or `VD_BUILD_CACHE`), so a new clone on the same computer needs no download. Run without --download to verify existing files without network access. All archives and executable members are verified before vendor files change. Different existing tools are backed up under local/runtime-backups. The script does not run downloaded code or touch user media.

The selected FFmpeg build enables GPL and version3, and does not enable nonfree. Exact source, build scripts, dependency sources and provenance must accompany the matching release. See source-manifest.json and ../docs/LICENSING.md. Current licenses and attributions under licenses/ are copied into the portable release.
