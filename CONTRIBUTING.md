# Submitting a plugin to the ncSender registry

Adding your plugin to this registry makes it discoverable inside every user's
**Plugins** panel — one click to install, and OTA updates when you cut a new
release. Anyone can submit; there's no first-party/community distinction.

## Before you submit

Your plugin must already exist and be installable on its own — the registry
just points at it. Concretely, you need:

- A **public GitHub repository** for your plugin's source code.
- A **GitHub release** on that repository, with the built plugin `.zip`
  attached as a release asset. ncSender downloads and installs from the
  latest release the user's platform supports.
- A `manifest.json` with `id`, `name`, `version`, `description`, `icon`, `repository`, `minAppVersion`
  and `platforms`. The Plugin Manager shows what it says.
- A **unique reverse-DNS ID** — e.g. `com.yourname.plugin-name`. IDs must be
  globally unique across the registry; pick something you own.

If you haven't written the plugin yet, see the
[plugin developer guide](https://docs.ncsender.xyz/plugin-dev/).

## Submitting

[**Submit a plugin**](https://github.com/siganberg/ncSender.plugins-registry/issues/new?template=submit-plugin.yml)
and paste the link to your repository. You don't edit any file here.

A bot reads your latest release and answers on the issue:

- **Approved**: it appears in the Plugin Manager within the hour.
- **Something is missing**: fix it in a new release, then comment `/check`.
- **Needs a person**: the maintainer looks at it. An author's first plugin always does.

## New releases

Just release on GitHub. The bot finds each new release within the hour, reads what changed and publishes
it. You don't open anything here. Until a release is approved, users keep the version they have.

A release is approved as one exact file. Don't replace the `.zip` of a published release; make a new one.

## What the bot looks for

It reads the code and never runs it. Make it easy to read:

- Ship readable code. Compressed or bundled code you wrote yourself has to wait for a person.
- Put libraries in the zip, unchanged from their npm release: the bot recognises them and doesn't need to read them.
  Don't load code from the internet, and don't use `eval` or `new Function` in your own code.
- Send data only where the plugin's purpose explains it.
- Don't move the machine, start the spindle or change `$` settings without the user asking.
- Keep `repository` in `manifest.json` on your own GitHub account.

## Removing a plugin

Open an issue from the account that owns the repository.
