# Valuations and money

The acquisition baseline captures analyzer estimates at purchase time. Re-analysis appends a new
snapshot rather than rewriting history. A value noted on the **Research** tab of an item is another
kind of estimate, and it is never edited either: a new opinion is a new entry. It is what a buyer
pays in all, shipping included. Where it stands for a selling price, the shipping that the buyer is
planned to pay is taken off first.

A sale is compared with one estimate from before it: the baseline, or else the expected selling
price of the possible purchase that the item was, or else the last value that was entered before the
sale. A value that is entered afterwards is no forecast, even if it carries an earlier day. A value
for another condition than the one sold is passed over, and so is an estimate from the purchase when
the item was sold in a worse condition than it was bought in. Both must be in the same currency. The
resale error is what the buyer paid minus the estimate.
Profit-estimate error is withheld because estimated gross profit and incomplete recorded profit are
not equivalent facts.

Acquisition cost is stored as integer USD cents. Marketplace values use exact decimal/scaled amounts
with explicit currency. Flipper does not convert currencies. Asking price, estimated resale, gross
sale proceeds, payout, and realized profit are different concepts and are labeled accordingly.
