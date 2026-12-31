<!--
SPDX-FileCopyrightText: Donovan Worrell
SPDX-License-Identifier: Apache-2.0
Catalyst-File-ID: urn:uuid:1e1461da-fd12-4132-a52b-3aec4f23e842
-->

# Cubix web asset inventory

Issue: [#33](https://github.com/dlworrell/openCUDA/issues/33). Checked December 26, 2026.

This lists what is still public on Cubix's websites. The full list is in [`config/cubix-web-inventory.json`](../config/cubix-web-inventory.json): 332 addresses, with status, size, SHA-256 and date for each file that could be read. No Cubix file is stored in this repository, because public access does not give permission to copy.

**The Xpander manuals and GPU Manager could not be checked.** They are on `www.cubix.com`, which stops automated visitors. A person needs to open them in a browser.

## Result

| Status | Addresses | Meaning |
|---|---:|---|
| `live` | 141 | Read, measured and hashed |
| `not-visited` | 93 | Linked from a page, but not opened. Mostly held back by the robots rule below, or on another site |
| `gone` | 66 | The server says the page does not exist |
| `unreachable` | 16 | All on `www.cubix.com`. The certificate was reported as expired |
| `robots-disallowed` | 14 | The site asks automated visitors to stay out |
| `refused` | 1 | A malformed link |
| `bot-check` | 1 | The home page sends visitors to a bot check |

## Highest priority: the reference platform

Open these in a browser, save private copies, and add their hashes to the inventory.

| Asset | Address | December 26 |
|---|---|---|
| Xpander Desktop Elite Gen 3 guide | `https://www.cubix.com/wp-content/uploads/2019/03/xpander-desktop-elite-g3-20190201.pdf` | Not checked |
| Xpander Rackmount Elite guide, two copies | `https://www.cubix.com/wp-content/uploads/2016/08/Xpander-Rackmount-Elite.pdf`, and the same name under `2017/05` | Not checked. Compare the hashes to see if they differ |
| Xpander Rackmount 8 5U guide | `https://www.cubix.com/wp-content/uploads/2016/08/Xpander-Rackmount-8-5U.pdf` | Not checked |
| Xpander Fiber 8 guide | `https://www.cubix.com/wp-content/uploads/2016/08/Xpander-Fiber-8-4URP.pdf` | Not checked |
| GPU Manager installers and console | Links on `https://www.cubix.com/gpu-2/` | Link targets still unknown |
| GPU Manager 1.3 documentation | `https://www.cubix.com/support/gpumanager/release_1.3/gpumanager_doc/installation.html` | Not checked |

All of these return "not found" on plain `cubix.com`, without `www`. That does not show that they are gone from `www`.

Two other sites list Xpander manuals, and were not opened: [Manuals.online](https://manuals.online/cubix/chassis/xpander-rackmount-8-5urp24/user-manual/1rno3) and [ManualsLib](https://www.manualslib.com/brand/cubix/chassis.html).

## Older products

These are still live on `cubix.com`, and matter less for the K80 system:

- CubixVision and GlobalVision 2.5 pages, and the GlobalVision manual.
- Manuals for the Density, SilverBullet and FC370 lines.
- File lists for BladePoint and BladeStation. Their chapters are listed but were not opened.
- The CMC 1.11 firmware page, found at `https://cubix.com/support/download/cmcapp/v1.11/cmc_app_v111.php`. It was not opened, so the firmware file itself is still unresolved.

`staging.cubix.com` still has the LaserBlade, LaserCube, LaserSystem, ToughBlade and SCIF pages.

One old link points to a numeric address instead of a name. It is kept in the inventory as a public link that Cubix published, and was not opened.

## The robots rule, and a choice for the owner

Both sites say `Disallow: /Support/`, with a capital S. The real folder is `/support/`. The standard treats capitals as different, so the rule does not strictly apply. This crawl took it as a request to stay out, and read only the support pages that issues #32 and #33 name.

Reading the whole older support tree would need the `--exact-case` option. That is the owner's decision.

## Source code

No public source code, developer kit, API or SNMP definition file from Cubix was found. The live pages have no link to one. This is not proof that none was published, because the `www` site and old copies could not be searched. The Internet Archive was not reachable from where this ran.

## Refresh and check

```bash
python3 scripts/preservation/web_inventory.py check config/cubix-web-inventory.json
python3 scripts/preservation/web_inventory.py crawl --config config/cubix-web-sources.json --output new-inventory.json
```

`check` reads the live pages and documents again, and reports any that changed or disappeared. It exits with 1 if it finds one. A site that cannot be reached is reported, but does not count as gone. The `preservation-check` workflow runs it once a month.

`crawl` waits two seconds between requests, obeys the robots file for every link it follows, and stops at a bot check. Addresses listed by hand in the configuration are read once whatever the robots file says. It never tries to pass one.
