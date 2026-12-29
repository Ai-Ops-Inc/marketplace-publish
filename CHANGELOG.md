# Changelog

Each release of the workflow, newest first. The section of a version is the text of its
release. A minor adds something, such as a builder, a Koios line or an input. A patch
corrects something. Nothing a caller of `v1` relies on is taken away.

<!-- One line for each item: GitHub keeps the line breaks in a release's text. -->

## v1.0.0

The first release.

- Publishes component libraries, stacks, packages, models and symbol packs from a GitHub release or a pushed version tag, one version for every listing the repository is linked to.
- Builds component libraries (`.kcl`) and stacks (`.kps`) for Koios 1.x with koios-component-builder 1.3.3, when the release carries no file for them.
- Publishes a built file only when its name and SHA-256 are those its own build gave.
- Builds and checks the files on a pull request, and publishes nothing.
- Gives the workflow that calls it what became of each listing, in the `results` output.
