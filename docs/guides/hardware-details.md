# Hardware details

The **Details** tab of an item holds what a buyer will ask: what it is, what state it is in, what
comes with it, and whether it is still under warranty. The [listing texts](listing-prep.md) are
written from these answers, so you enter each of them once.

## Choose a category

The category decides which questions Flipper asks. Choose one when you add an item, or later on its
**Details** tab.

| Category | Some of the questions |
| --- | --- |
| Processor (CPU) | Cores and threads, socket, clocks, packaging, overclocked, delidded, stress tested |
| Graphics card (GPU) | Video memory, length, width in slots, power connectors, used for mining, repasted |
| Motherboard | Socket, chipset, form factor, memory type, BIOS version, socket pins inspected |
| Memory (RAM) | Capacity, kit layout, speed, latency, overclocking profile, memory tested |
| Solid state drive (SSD) | Capacity, NVMe or SATA interface, form factor, health, data written, securely erased |
| Hard drive (HDD) | Capacity, speed, recording method, drive health, reallocated sectors, securely erased |
| Cooler or fan | Cooler type, radiator size, sockets, mounting hardware complete, pump and fans tested |
| Power supply (PSU) | Wattage, efficiency, modularity, all original cables included, load tested |
| Computer case | Largest motherboard, side panel, radiator support, longest graphics card |
| Complete computer | Type, processor, graphics card, memory, storage, data erased, locks removed |
| Monitor or peripheral | Device type, screen size, resolution, refresh rate, dead pixels |
| Other PC part | Part type, compatibility, color |
| General item (not PC hardware) | Brand and model only |

Brand, model, and part number are asked for everything. When you switch to another category, answers
that it has no question for are dropped once you save. The history keeps them, so the change can be
undone.

**Leave blank what you have not checked.** Flipper never fills in a specification, not even one that
it could know, because a wrong one in a listing is a reason for a return. A blank is not a "no": the
listing text leaves it out, and the page of the text asks for what a buyer needs to know.

## Condition

| Choice | Use it for |
| --- | --- |
| New | Never used and never opened |
| Open box | Opened, but not used beyond a look or a test |
| Used, tested working | Used, and you tested that it works |
| Used, not tested | Used, and you could not test it |
| For parts or not working | Broken, or sold without a promise that it works |

**How it looks** is a second question, from **Like new** to **Poor**, because a card can work
perfectly and still be scratched. **What a buyer should know** is your own text about how you tested
it and how it was used. It goes into the listing text word for word. Flaws have a list of their own
on the [Listing text](listing-prep.md) tab. **What to check on this kind of item** lists what often
goes wrong with it.

When you change the condition, the [value](prices-and-values.md#give-an-item-its-value) that you
gave the item before no longer counts, because it was for one in the old condition.

## What comes with it

Tick what is included, and write down everything else, one thing per line. **Missing** is as
important: the listing text names it, so nobody can be surprised by a missing backplate.

## Warranty

Record whether the warranty is active, when it ends, and whether it moves to the next owner. An
active warranty counts as expired from the day after its last one, without any change by you, and
the overview says when it ends within 60 days. The listing text says it with the date.

## Serial numbers

A serial number proves which unit you sold. That helps when a buyer sends back another one than the
one they got. It also identifies one exact device, so Flipper treats it more carefully than anything
else that you record:

- The page shows the last four characters, and nothing at all of a short number. **Show** reveals
  one of them, until you leave the page.
- Flipper never puts it into a listing text. A title, a note, or a flaw that you type yourself is
  copied as it is, so keep serial numbers out of those.
- The history says that a serial number was added or removed, and never which one.
- Reports and CSV files never contain it. The [export of all records](data-export.md) leaves it out
  unless you tick **Include serial numbers**.
- A [backup](../operations/backup-boundary.md) contains it, because a backup is a complete copy.
  Keep backups private.
- **Remove** erases it from your records, and nothing brings it back. The backups that you make from
  then on do not have it any more. A backup from before still has it, and so do an export for which
  you ticked **Include serial numbers** and the [copy from before an
  update](../getting-started.md#install-a-newer-version). Delete those if the number has to be gone.
  As with everything that is deleted on a computer, special tools may find traces until the disk
  uses the space again.

An item can have several serial numbers, such as the two modules of a memory kit. Say what each one
belongs to.

## Add another one like it

**Add another like it** on the overview opens the form for a new item with the title, the brand, the
model, and the specifications of this one. The price, the condition, the test results, what is
included, and the warranty are not copied, because they belong to one unit.
