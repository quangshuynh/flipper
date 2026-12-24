# Numbers and the life of an item

## Numbers

Everything that you may want to point at has a short number. Flipper counts up, writes the number
together with the record, and never gives it to anything else, even after you archived, voided, or
removed what had it.

| Number | What has it |
| --- | --- |
| `Q0001` | An item in your inventory |
| `P0001` | A possible purchase |
| `M000001` | A price that you found for something similar |
| `E000001` | A cost that you added to an item |
| `L000001` | A listing on a marketplace |
| `O000001` | An offer from a buyer |
| `S000001` | A sale |
| `C000001` | A selling cost of a sale |
| `R000001` | A return |

The Q-number is also what connects an item with eBay: put it into the custom label (SKU) of the
listing, exactly as Flipper writes it. A link to a marketplace never replaces the number, and it
does not prove that something was sold.

## The states of an item

```text
acquired  <-->  listed  -->  sold
    ^              |
    |              v
    +----------  archived
```

| State | How an item gets there |
| --- | --- |
| **acquired** | You added it. It returns here when its last listing ends, when you bring it back from the archive, or when a sale did not hold and it is not listed anywhere |
| **listed** | You noted a first listing, or matched one from eBay |
| **sold** | You recorded or imported a sale. An item can be sold without ever being listed |
| **archived** | You took it out of stock [without selling it](../guides/inventory-attachments.md#take-an-item-out-of-stock) |

An item that you archived can also come straight from **acquired**. Only something in the archive
can be brought back from it. A sold item gets back into stock by a return, or because you void the
sale.

Flipper keeps the days of these steps as far as it knows them, and it does not make up the others.
An item that was sold without a listing has no listing day. Dates that contradict each other are
refused, such as a purchase after the sale, a return before it, or a second sale from before the
item came back.

## The history

What you change on an item is written down with the moment, the old value, and the new one: edits,
costs, planned prices, listings, offers, sales, returns, and what you did to take something back.
The history itself cannot be edited. That is why it only says that a listing text or the note of a
sale changed, and not what it said. A mistake stays visible that way, but it does no harm, because
you can [correct it](../guides/inventory-attachments.md#history-and-mistakes).

Versions before schema v16 kept no history. For the time before that, the page of an item says so
instead of making something up.
