<!--
SPDX-FileCopyrightText: Donovan Worrell
SPDX-License-Identifier: Apache-2.0
Catalyst-File-ID: urn:uuid:41dd8aef-218b-4a08-8f8e-e04a37d4ef47
-->

# HP ProLiant DL380p Gen8 asset inventory

Issue: #36

This is the human-readable index for the machine-readable manifest in `config/hpe-dl380p-gen8-assets.json`.

## Record fields

Each asset should identify:

- component family
- hardware option/model
- operating-system family
- support class
- file/document name
- version/revision
- release date
- vendor document/support ID
- source URL
- retrieval date
- checksum and algorithm when known
- applicable PCI/USB/platform identifiers when known
- redistribution/license status
- live/dead/gated status
- archive/Wayback location if needed
- applicability to the actual openCUDA reference server: `unknown`, `not-installed`, `installed`, or `candidate`
- notes

## Inventory

Checked December 26, 2026. **None of this says what is installed in the openCUDA server.** That needs [the lab session](../LAB_SESSION.md).

| Source | What it lists | Where |
|---|---|---|
| HPE's Linux package repositories | 342 packages, with HPE's checksums | [Manifest](../../config/hpe-dl380p-gen8-assets.json) |
| HPE's Gen8.0 service pack contents page | 853 components for Windows, Linux and VMware | [Component list](../../config/hpe-spp-gen8.0-postprod-contents.csv) |
| HPE documents | Guides, QuickSpecs and release notes | [Manifest](../../config/hpe-dl380p-gen8-assets.json) |

### Firmware for this model

These are the newest versions in the public repositories. HPE may have newer ones behind a sign-in.

| Component | Version | Note |
|---|---|---|
| System ROM, family P70 | 2019.05.24 | |
| iLO 4 | 2.81 | |
| Smart Array P420i and relatives | 8.32 | |
| Power management controller | 3.3 | |

The packages for these four were downloaded and matched HPE's own SHA-1. Their SHA-256 is recorded, and the files were deleted.

### Network, Fibre Channel, disks and other options

The component list has 45 network, 14 Fibre Channel, 197 SAS disk and 131 SATA disk firmware entries. They cover all Gen8 servers, so check the hardware before you use one.

### Windows

| Family | Newest entry in the component list |
|---|---|
| Smart Array driver, Server 2012 x64 | 62.28.0.64 (C) |
| Broadcom 1 Gb network driver, x64 | 17.4.0.0 (B) |
| Chipset identifier, Server 2012 and 2012 R2 | 8.2.0.0 (E) |
| USB 3.0, Server 2008 R2 | Intel 4.0.0.36 (B), Renesas 3.0.23.0 (B) |
| Insight Management Agents, x64 | 10.60.0.0 |
| Smart Storage Administrator, x64 | 2.65.7.0 |

The list has file names, not checksums. The one Windows file tried, `cp031025.exe`, returned "not found" in the public folder, so expect to need a sign-in.

### Linux packages from HPE

The Red Hat Enterprise Linux 7 repository has 57 driver packages and 41 utilities. A current Linux kernel does not need HPE's drivers, because it has its own.

### Open-source drivers

| Device | Linux | FreeBSD | OpenBSD | NetBSD |
|---|---|---|---|---|
| Smart Array P420i, `103c:323b` | [`hpsa`](https://github.com/torvalds/linux/blob/master/drivers/scsi/hpsa.c) | [`ciss`](https://github.com/freebsd/freebsd-src/blob/main/sys/dev/ciss/ciss.c) | [`ciss`](https://man.openbsd.org/ciss.4) | [`ciss`](https://github.com/NetBSD/src/blob/trunk/sys/dev/pci/ciss_pci.c) |
| Broadcom BCM5719, the 331FLR network card, `14e4:1657` | [`tg3`](https://github.com/torvalds/linux/blob/master/drivers/net/ethernet/broadcom/tg3.c) | [`bge`](https://man.freebsd.org/cgi/man.cgi?query=bge&sektion=4) | [`bge`](https://man.openbsd.org/bge.4) | [`bge`](https://man.netbsd.org/bge.4) |

Each was found in that system's source or manual. None was tested here. SATA, USB, iLO and optional cards are not mapped yet, and depend on what is installed.

### Service packs

- **2017.04.0** is the last regular service pack with G7 and Gen8 parts, according to its release notes. Later Gen8 packs are "post-production".
- **Gen8.0** post-production: the contents list is public.
- **Gen8.1** post-production: needs an HPE sign-in. A third-party page gives the file name `P03093_001_spp-Gen8.1-SPPGen81.4.iso` and an MD5. HPE has not confirmed either.

## Gaps

- [ ] Confirm the Gen8.1 file name and checksum with an HPE account.
- [ ] Get checksums for the Windows components.
- [ ] Map SATA, USB, iLO and optional cards to open-source drivers.
- [ ] Record the installed hardware and firmware.

To refresh the package records, run `python3 scripts/preservation/hpe_repository.py --help`.

## Reference-server applicability

Do not infer installed hardware from generic DL380p Gen8 option lists. Reference-host applicability must be established from measured inventory evidence.
