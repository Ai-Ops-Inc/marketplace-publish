# Security

## Report a vulnerability

Use [Report a vulnerability](https://github.com/Ai-Ops-Inc/marketplace-publish/security/advisories/new)
on this repository's Security tab. Only Ai-OPs sees the report. Do not open a pull request
for it, because pull requests are public.

Please say which version or commit the run used, what someone could do, and how to repeat
it. Leave out tokens and grants. A grant is the permission the marketplace gives a run for
one listing, for 15 minutes. A run's log masks both, and a copy from elsewhere may not.

A vulnerability in Koios, the portal or a listing on the marketplace can be reported here
too.

## What is in scope

- A way for a publisher's code, a release, a pull request or a listing's text to run a
  command in the Find or Publish job, or to get a token or a grant.
- A way to publish on a listing from a repository, a workflow or a commit it is not linked
  to.
- A way for a job outside this workflow to have its file published as one the workflow built.
- A lock that installs something other than what its hashes say.
- A way to change what `v1` or a release runs.

That the Build job runs the code of the repository it builds is how it works, so that code
can change the file. The job has no token to sign in with and no secret.

## Which versions get fixes

`v1` gets every fix, as a new release that `v1` then names. An earlier release is not
changed. A workflow pinned to a commit gets a fix when you move the pin.

If a release turns out to be unsafe, Ai-OPs moves `v1` off it and the marketplace stops
accepting its commit. A run at that commit then fails with `WORKFLOW_NOT_ACCEPTED`.
