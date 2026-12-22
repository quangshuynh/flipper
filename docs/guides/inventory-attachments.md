# Your inventory

The inventory is the list of everything you own, have sold, or took out of stock. It lives in one
database on your computer, and what it says counts. A marketplace can be linked to it, but nothing
from a marketplace changes it on its own.

## The list

**Inventory** shows what each item has cost you so far, what you ask for it, what it is worth, and
how long you have had it. The last column names the next thing to do.

- **Search** finds a Q-number, a title, or a part number.
- **To do** lists the items that need the same thing, such as a price, a value, or photos. The
  dashboard counts them the same way.
- **Status**, **Category**, and **eBay link** narrow the list, and **Sort** orders it.
- **Export CSV** saves the list as a [file](data-export.md) for a spreadsheet.

## The page of an item

The top of the page says what to do next and what is known about the money. The tabs hold the rest:

| Tab | What you find there |
| --- | --- |
| **Overview** | What it is, where it came from, notes, the latest changes, photos and files |
| **Details** | [Category, condition, specifications, accessories, warranty, and serial numbers](hardware-details.md) |
| **Costs** | [What you paid and what you spent on it since](acquisition.md#what-it-cost-you) |
| **Research** | [Prices of similar ones, and what it is worth](prices-and-values.md) |
| **Pricing** | [The fees, the lowest price without a loss, and the price for your target](pricing-and-fees.md) |
| **Listing text** | [A title and a description to copy](listing-prep.md) |
| **Selling** | [Where it is listed, the offers, and the sale](listings-and-offers.md) |
| **History** | Everything that happened to the item |

**Edit item** changes the title, where and when you bought it, the notes, and the link to your eBay
listing. A purchase cannot be dated after the sale of the item.

**Notes** are for you alone. They never appear in a listing text.

## History and mistakes

Flipper writes down every change of an item with the values before and after it. Nothing is ever
removed from the history, so you can always see what a number used to be.

A mistake is taken back where it happened:

| What went wrong | How to take it back |
| --- | --- |
| An edit of the item, of its purchase costs, or of its details | **Undo this edit** in the history |
| A cost that was never spent | **Void** it on the Costs tab, and **Restore** it if it was right |
| A sale that never happened | **Void this sale** on the [page of the sale](sales-accounting.md#when-something-went-wrong) |
| A return that did not happen | **Cancel return** on the page of the sale |
| A listing or an offer that you closed too early | **Make it active again** or **Reopen the offer** |
| An item that you archived | **Bring back to stock** |

An edit can be undone as long as everything it set is still in place. If one of the values was
changed again since, undo the newer edit first. An undo is an entry of its own, so it can be undone
as well.

The history of older items starts with the day on which Flipper began to keep one. It invents
nothing about the time before.

## Take an item out of stock

Use **Take it out of stock without selling it** on the overview when you keep something, give it
away, or lose it. You choose what happened:

| Reason | What it means for your results |
| --- | --- |
| Thrown away or recycled | What it cost you counts as a loss |
| Lost, stolen, or destroyed | What it cost you counts as a loss |
| Kept for my own use | It leaves your stock and is no loss |
| Entered by mistake | It leaves your stock and is no loss |
| Split into other items | It leaves your stock and is no loss |
| Other | It leaves your stock and is no loss |

An archived item keeps its number, its costs, its files, and its history.

## Photos and files

Photos, receipts, and other documents belong to an item. Add them on the computer that runs Flipper:

```bash
python main.py inventory attach Q0001 photo.jpg
python main.py inventory attach Q0001 receipt.pdf --category receipt
python main.py inventory attachments Q0001
python main.py inventory remove-attachment Q0001 ATTACHMENT_ID
```

Flipper takes JPEG, PNG, WebP, and PDF files of up to 25 MiB, and checks that a file is what its
name says. The categories are `product_photo`, `receipt`, `supporting_document`, and `other`. The
first photo leads the overview, and all of them are shown beside the [photo
checklist](listing-prep.md#flaws-and-photos) of the listing text. A photographed receipt is not
among them, so give it its category. The web pages show files but do not take or delete them.

The files are stored in the `attachments` folder beside the database, under names that Flipper
chooses. A [backup](../operations/backup-boundary.md) holds both together. Do not copy one without
the other.
