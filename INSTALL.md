# NOMA Connect installation and updating

Install the latest stable release from [Releases](https://github.com/krisrice1990-alt/noma-connect/releases)
or the Marketplace. See [model coverage](docs/model-coverage.md) for supported
products and [local control](docs/local-control.md) for network requirements.

## New installation

Use the [Marketplace steps in the README](README.md#marketplace), or install manually:

1. Download the published `noma-connect.zip` release asset.
2. Extract its contents into `/config/custom_components/noma_connect`.
   `manifest.json` must be directly inside that directory, not a nested
   `custom_components` folder. Keep the directory name unchanged.
3. Restart Home Assistant to load the installed Python code.
4. Go to **Settings → Devices & services → Add integration → NOMA Connect**.
5. Choose **Advanced Christmas only**, **NOMA iQ only**, or **Both services**.
6. For both, choose shared credentials or enter the separate app logins. Shared
   credentials must authenticate with both services; sessions remain independent.

Devices must already be added to the corresponding app. Setup starts in **Auto**,
which prefers supported local connections and retains cloud fallback.
**Configure → Connection mode** offers **Auto**, **Local only**, and network overrides.
Both modes attempt cloud discovery on every integration load. Local only stops
cloud requests afterward until the next load. See [local control](docs/local-control.md).

## Updating an existing NOMA Connect installation

Update through the Marketplace or replace the files in
`/config/custom_components/noma_connect`, then restart when prompted.
Keep the entry, accounts, device IDs, entity IDs, and existing references intact.

### Prereleases

To opt into prereleases when available, open the repository device under
**Settings → Devices & services → Marketplace**, enable its disabled diagnostic
**Pre-release** entity, then turn that switch on. Stable releases remain the
normal update choice when this option is off.

## Reauthentication and offline devices

Use Home Assistant's reauthentication prompt if credentials are rejected. Auto
retries temporary service failures. In Local only, failed load-time discovery can
use saved account-bound inventory and keys; without a usable cache setup cannot
complete. There is no ongoing cloud retry after that discovery phase in Local only.

Unplugged devices may be unavailable; do not delete or re-pair them merely because
they are powered off.

## Configuring an existing account

**Configure** retains the existing service/shared/separate credential choices and
entity identity. Duplicate service/account assignments are blocked. Reauthentication
keeps the original selected account identity and the same entry. Saving connection
mode or network options reloads the integration and starts a fresh discovery phase.
