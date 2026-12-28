<!--
SPDX-FileCopyrightText: Donovan Worrell
SPDX-License-Identifier: Apache-2.0
Catalyst-File-ID: urn:uuid:bb1f7301-a889-4bc0-8b20-8c9da65f27c4
-->

# Cubix vendor status

Issue: [#32](https://github.com/dlworrell/openCUDA/issues/32). Checked December 26, 2026.

**Conclusion: treat the Xpander as orphaned but maintainable.** Cubix does not answer, and its public material is going stale. No evidence was found that the company has closed, been sold or passed its products to someone else. Do not write that it has.

## Two separate questions

| Question | Answer | Confidence |
|---|---|---|
| Does the company still exist legally? | Not confirmed. A 2026 tax roll lists property under its name. The state's own record has not been checked | Low |
| Does it still make or support Xpander hardware? | No sign of it. Telephone and email were not answered, as reported in issue #32 | Medium |
| Has another company taken over the products? | None found | Low, because a missing report proves little |

## Evidence

| What | Source | How it was checked |
|---|---|---|
| The former factory at 2800 Lockheed Way was sold in August 2021. Redwood Materials uses that address | [Property record](https://www.homes.com/property/2800-lockheed-way-carson-city-nv/3xlkmlxlsexvw/), [Redwood Materials](https://www.redwoodmaterials.com/privacy/) | From issue #32 |
| The current address, 2800 Arrowhead Drive, is offered for sale and for lease | [LoopNet](https://www.loopnet.com/property/2800-arrowhead-dr-carson-city-nv-89706/32510-00507105/), [Century 21](https://commercial.century21.com/real-estate/carson-city-nv/LCNVCARSONCITY/) | Search summaries. The two asking prices differ, $3.7 million and about $3.0 million |
| Carson City's 2026 assessment roll lists Cubix property | [Assessment roll](https://www.carsoncity.gov/home/showpublisheddocument/92577/639010453305600000) | From issue #32 |
| The main website sends automated visitors to a bot check. In this check, the secure address also reported an expired certificate | `www.cubix.com` | Fetched. The check ran behind a network proxy, so confirm the certificate in a browser |
| Files on the older support pages were last changed on February 27, 2023 | [Asset inventory](CUBIX_ASSET_INVENTORY.md) | Fetched |
| No news of a closure, sale or transfer | Web search | Search only |

## What a person must check

These need a telephone, an email account or a browser that passes a bot check:

- [ ] The Nevada business search, [SilverFlume](https://esos.nv.gov/EntitySearch/OnlineEntitySearch), for "Cubix Corporation": status, license, latest list of officers and its date.
- [ ] Carson City's business license records for 2800 Arrowhead Drive.
- [ ] One dated call and one dated email to the published contacts.
- [ ] Whether the certificate for `www.cubix.com` has expired.

Write only the date, the source and the result here. Leave out private names and telephone numbers.

## Maintenance recommendation

1. **Assume no vendor help.** Do not plan any step that needs Cubix to answer.
2. **Depend on standard parts.** One Cubix manual says that the enclosure needs no driver of its own, only drivers for the cards inside it. That was read in the Xpander Fiber 8 guide, as quoted in issue #33. Confirm it on the installed model.
3. **Save the manuals now.** Open them in a browser and keep private copies. See the priorities in the [asset inventory](CUBIX_ASSET_INVENTORY.md).
4. **Record the hardware.** Follow step 1 of the [lab session guide](LAB_SESSION.md). Part numbers decide which spares are worth buying.
5. **Protect the parts that wear.** Issue #33 quotes a rating of 250 matings for the host cable connector. Leave it plugged in, and look for a spare host card and cable first.

Move to another PCIe expansion system if a switch board, host card or host cable fails and no used replacement can be found, or if the power supplies cannot carry the K80 load.
