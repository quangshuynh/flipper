# Listing texts

The **Listing text** tab of an item writes the title and the description that you need to sell it.
You read them, change what you like, copy them, and post them yourself. Flipper never publishes,
changes, or ends anything on a marketplace, and it never contacts a buyer.

## One text for each marketplace

Choose the marketplace at the top. Each one gets a text in the form that it expects:

| Marketplace | What is special about it |
| --- | --- |
| eBay | Title of up to 80 characters, no prices, links, or contact details in the text |
| Facebook Marketplace | Title of up to 99 characters |
| r/hardwareswap | The title says `[USA-XX] [H] … [W] …`, the price is in the text, and the text is Markdown |
| Mercari | Title of up to 80 and text of up to 1,000 characters. Specifications that do not fit are left out first |
| Craigslist | Title of up to 70 characters |
| Plain text | For a message, a forum, or any other place. The price is part of the text |

**About …** below the checks names the rules that Flipper knows, how it knows them, and where to
look them up. Some limits come from other websites and not from the marketplace itself, so its own
form has the last word.

## Where the words come from

The text is put together from what you recorded: the [details](hardware-details.md) of the item, its
condition in plain words, what comes with it and what is missing, the warranty, the flaws, and the
price where it belongs into the text. There is no AI behind it. The same records always give the
same text.

What you did not record is left out, not guessed. What the item cost you, where you bought it, your
private notes, and its serial numbers can never get in, because the part of Flipper that writes the
text does not receive them.

An item that stands for several units is offered as one lot, because its price is for all of them:
the title starts with a number like `3x`, and the text says that they are sold together for one
price. To offer each one by itself, set the quantity to 1, correct the cost, and [add the
others](acquisition.md#add-an-item) as items of their own.

As long as you change nothing, the text follows the records: correct the capacity on the **Details**
tab, and the text is right again. Once you choose **Save text**, your own version stays as it is,
one for each marketplace. **Start over from the records** shows the written text again, and nothing
is replaced until you save it.

## Flaws and photos

Enter one flaw per line under **Flaws to disclose**, or `None` if you looked and found none. The
text for every marketplace names them. When you have changed a text yourself and a flaw is no longer
in it, Flipper says so.

**Photos to take** lists what a buyer wants to see of this kind of item, such as the pins of a
processor or the label of a power supply. Photos that you [keep with the
item](inventory-attachments.md#photos-and-files) are shown below the list.

## Before you post

The checks beside the text have two parts:

- **Before you post** names what has to be settled: a missing condition or price, a title that is
  too long, a gap like `[USA-XX]` that you have to fill in, or two records that cannot both be true,
  such as a new item that was used for mining.
- **Worth a look** names what would make the listing better, such as a missing brand.

They are advice. Flipper does not stop you from copying a text.

**Also enter on …** says what to choose in the marketplace's own form: the condition in its words,
the price, and the shipping. **What to test on it** reminds you of what buyers ask.

## Copy it

**Copy title** and **Copy description** put the text on your clipboard. These buttons need a small
script, the only one in Flipper. If your browser does not run it, they stay hidden, and you can
select and copy the text by hand. That also works on a phone in your own network, where browsers do
not always allow a page to use the clipboard.

After you have posted it, [note where it is listed](listings-and-offers.md) to follow its price and
its offers.

## Texts from earlier versions

Before schema v22, an item had one draft for all marketplaces. If you wrote one, it is still there
as your eBay text, and its flaws, prices, and shipping were kept as well.

The condition that you chose for the draft is only offered, because it could say **Used** without
saying whether you had tested the item. As long as the item has no condition of its own, its
**Listing text** and **Details** tabs name the one from the draft. **Take it over** fills it into
the form, and it counts once you save the details.
