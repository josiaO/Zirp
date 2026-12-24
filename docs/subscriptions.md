# Subscriptions: VIP, VVIP and season parking paid online

Drivers who park for a month or more (VIP, VVIP, season) can apply online, be
approved by the mall, and then pay for their cars with mobile money from a
private payment link. While an account is paid, all its paid cars can enter.

## How it works, end to end

1. **The driver applies** from the portal's front page (section *Monthly parking
   account*, which lists your plans and prices) or directly at `/apply`.
   Receipt QR codes open the receipt page, never this section. They give their
   name, phone, optional email, whether the cars are personal or a company's
   (company name), the plan they want, their plates (up to 20), and a reason.
   They say whether they run a business inside the mall. Choosing a plan is
   optional (*Not sure yet*); applications are accepted even before any plan
   is set up, and staff then pick the plan when approving. This is information
   for the mall only: people without a business can apply and be approved the
   same way.
2. **The mall is notified.** A staff notification is created and sent by SMS,
   email or webhook to every alert recipient (Settings -> Integrations -> Alert recipients). The driver
   gets a reference (`AP-XXXXXX`) and a private status page `/a/<token>`.
3. **Staff review** in the desktop app: Parking -> *Applications…*. Approve
   (choose the plan, trim the plate list, add a note) or decline (a note is
   required). Approving creates a vehicle group (private or company fleet)
   with billing set to *subscription*, registers its cars and creates the
   payment link. If a plate already belongs to another group the approval is
   refused so nothing is silently moved. The driver gets an SMS with the link
   when the site has a public base URL (see Setup).
4. **The driver pays** on `/m/<token>`. They pick a plan, the number of
   months (or weeks/days/years, as the plan says) and the number of cars. The
   price is quoted live by the Site Service and grows as they add time or
   cars. They enter their phone and approve the ClickPesa prompt. The page
   waits for the payment and shows the new paid-until date.
5. **Changing plan.** The driver may pay for a different plan than the one
   they were approved for. The payment is accepted, and the mall gets a *plan
   changed* notification so staff can follow up.

## Lost links

On the front page, *Already applied? Get your link by SMS* texts the links of
every account and open application made with that phone number to that
number only. The page gives the same answer whether or not the number is
known, and it is limited to 3 requests per 10 minutes per client. It needs
the public receipt URL (see Setup) to build the links.

## Plans and pricing

Plans are set in Parking -> *Subscription plans…*. Each plan has:

| Field | Meaning |
|---|---|
| Name, description | Shown to drivers |
| Access plan | Which access plan (VIP, VVIP, Season…) a paid car gets at the gate |
| Unit, price per unit | Day, week, month or year, and the price per car per unit |
| Min / max units | The shortest and longest period a driver can buy at once |
| Length discounts | e.g. `3:5, 12:15` = 5 % off from 3 units, 15 % off from 12 |
| Car discounts | e.g. `2:10, 5:20` = 10 % off from 2 cars, 20 % off from 5 |
| Online | Whether drivers can pay for it on the portal. Plans that are not online can still be applied for; they are paid at the office |
| Enabled, order | Hide a plan or change the order it is listed in |

The price is `price × units × cars`, then the best length discount, then the
best car discount, rounded to whole shillings. Example: 150,000 per month,
12 months, 2 cars, tiers above → 3,600,000 − 15 % − 10 % = **2,754,000**.
The plan dialog shows a live example as you type.

## Seats and the gate

A subscription account lets in as many cars at once as it has paid for. A
company paying for 3 of its 5 registered cars has 3 seats: any 3 of the 5
can be inside together, the 4th is treated as a normal visitor. When the
paid period ends, all its cars are charged as visitors again until the next
payment. Accounts with billing *manual* keep working exactly as before.

A new payment made before the current period ends starts when it ends, so
renewing early never loses days. Note that buying more cars mid-period also
starts after the current period; to add cars immediately, record a desk
payment with a note.

## Desk payments and links

From the vehicle-groups window (*Subscription…* on a group) staff can:

- record a cash or other desk payment (an amount different from the quote
  needs a note);
- see the payment history and paid-until date;
- create a new payment link (the old one stops working) or remove it.

## Setup

- **Public receipt URL** (System settings, the same address the receipt QR
  codes use): needed so the
  SMS sent on approval contains a full link to the payment page.
- **Alert recipients** (Settings -> Integrations -> Alert recipients): who receives application,
  payment and plan-change notifications.
- **ClickPesa** must be configured for online payment. Without it the payment
  page tells drivers to pay at the parking office, and no payment is started.
- The public pages need the *public web payments* module, as for receipts.

## Privacy

Public pages work only with long random tokens. There is no plate search;
nobody can see another account's cars or payments. Requests are rate
limited per category (applications: 10 per 10 minutes per client).
