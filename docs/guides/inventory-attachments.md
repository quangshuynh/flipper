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
listing. A purchase cannot be dated after the sale of the item. On eBay, a SKU and a listing ID
belong to one item each. If another item has one already, Flipper names it. A number without a
marketplace counts as one on eBay.

**Notes** are for you alone. They never appear in a listing text.

## History and mistakes

Flipper writes down what you change on an item, with the values before and after it. The prices that
you plan and the flaws that you disclose are part of it. Nothing is ever removed from the history,
so you can always see what a number used to be.

For the same reason some words are not repeated there. Of the texts that you write for a listing,
and of the note of a listing, an offer, a sale, a trip, or something you archived, the history only
says that they changed. Why a buyer returned something, or why you voided a sale or a cost, stands
beside that sale or cost and nowhere else. Serial numbers never appear in the history. The notes of
the item itself do, because an edit of them can be undone. Your [fees](pricing-and-fees.md) are a
setting: if you change them, every item that uses them follows without an entry of its own.

A mistake is taken back where it happened:

| What went wrong | How to take it back |
| --- | --- |
| An edit of the item, of its purchase costs, or of its details | **Undo this edit** in the history |
| A price that you planned, or a flaw | Enter the earlier one again. The history says what it was |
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
away, lose it, or send it back. You choose what happened and the day it left:

| Reason | What it means for your results |
| --- | --- |
| Thrown away or recycled | What it cost you is a loss of that month |
| Lost, stolen, or destroyed | What it cost you is a loss of that month |
| Sent back to the seller | What was not refunded is a loss of that month |
| Split into other items | No loss. Its parts carry the cost, once you give it to them |
| Kept for my own use | No loss. What it cost you is in no result, but Insights names it |
| Other | No loss. What it cost you is in no result, but Insights names it |
| Entered by mistake | No loss, because you never had it |

An archived item keeps its number, its costs, its files, and its history. **Correct when or why it
left** changes the reason, the day, or the note. **Bring back to stock** returns the item.

### Send something back to the seller

Leave the item in stock while you wait for the refund, because your money is still in it. Then
choose **Sent back to the seller** and enter what the seller paid back, or 0 if nothing came back.
**Sending it back cost you** is for the return label. Both become costs of the item, so **You lost**
is what the purchase cost you in the end.

If you bring the item back to stock later, both stay among its costs, because Flipper cannot know
whether the money was really paid. The page names them. Void what no longer applies on the **Costs**
tab. What still counts is not asked for again when the item leaves another time, so that no amount
counts twice.

If you keep the item and the seller only paid a part back, that is a **Refund from the seller**
under [Costs that came later](acquisition.md#costs-that-came-later).

### Divide a lot or part out a computer

Flipper cannot divide an item by itself. Do it by hand, so that no part of the cost gets lost:

1. Look up on the **Costs** tab what the whole cost you, and decide which share of it each part
   carries. A fair way is to go by what each part should sell for. The shares have to add up to the
   cost of the whole.
2. Add every part as an item of its own. Its share is the **Price**, with **The price is everything
   I paid** ticked. Take the source and the purchase date from the whole, and write its number into
   the notes.
3. Take the whole out of stock as **Split into other items**.

It is the other way around when something from your stock goes into another item, such as memory
that completes a computer. Take the memory out of stock as **Other**, and add what it had cost you
to the computer as **Replacement parts**.

## Photos and files

Photos, receipts, and other documents belong to an item. Add them on the computer that runs Flipper:

```bash
python main.py inventory attach Q0001 photo.jpg
python main.py inventory attach Q0001 receipt.pdf --category receipt
python main.py inventory attachments Q0001
python main.py inventory remove-attachment Q0001 ATTACHMENT_ID
```

Flipper takes JPEG, PNG, WebP, and PDF files of up to 25 MiB, and checks that a file is what its
name says. The categories are `product_photo`, `receipt`, `supporting_document`, and `other`. A
picture is a photo of the item unless you name another category. The first photo leads the overview,
and all of them are shown beside the [photo checklist](listing-prep.md#flaws-and-photos) of the
listing text. A photographed receipt does not belong there, so give it its category. The web pages
show files but do not take or delete them.

The files are stored in the `attachments` folder beside the database, under names that Flipper
chooses. A [backup](../operations/backup-boundary.md) holds both together. Do not copy one without
the other. When a file is missing there, no backup can be made, because it would not be complete:
copy the file back, or remove its entry with `remove-attachment`, which works without the file, too.
