# Entryloc: your first time

Entryloc turns a client's bank statement into Tally entries. The AI suggests a ledger for each line; you check
the suggestions, Entryloc writes the entries to a **copy** of the client's company in TallyPrime, and only after
you approve does anything reach the **real books**.

This guide takes you from nothing to your first posted statement. The one-time setup takes about an hour; after
that, a statement takes minutes of your time.

> Entryloc is at an early stage. If any step doesn't work for you, write to us for help with setup: we'd rather
> fix the step than have you stuck.

---

## 1. What you need

| | |
|---|---|
| A Windows PC | The same PC runs TallyPrime, the AI model and Entryloc. |
| TallyPrime | With the client's company. |
| Memory | We test on a PC with 16 GB of RAM and 4 processor cores. On a PC like that an AI answer takes from several seconds to about a minute; a graphics card makes it much faster. |
| Disk space | About 8 GB free (the AI model is about 6 GB). |
| Internet | Only for the one-time downloads. Client data never needs it. |

---

## 2. One-time setup

### Step 1: Let Entryloc talk to TallyPrime
1. Open TallyPrime.
2. Press **F1 (Help) → Settings → Connectivity**.
3. Set **TallyPrime acts as** to **Server** (or **Both**) and the **port** to **9000**.
4. Keep TallyPrime open whenever you use Entryloc.

Entryloc only talks to TallyPrime on this PC. Port 9000 does not need to be open to the internet or your network.

### Step 2: Make a copy of the client's company
Entryloc writes every entry to a copy first, so you can look at it in TallyPrime before the real books change.

1. In TallyPrime, back up the client's company and restore it as a second company with a new name, for example
   *Northgate Trading Ltd (Copy)*.
2. Keep the copy's voucher numbering the same as the real company's. Entryloc checks this and warns you if they
   differ.
3. Load both companies in TallyPrime (the real one and the copy).

> **TallyPrime in educational mode** only accepts dates on the 1st, 2nd and 31st of a month. Entryloc warns you
> about other dates, but Tally will refuse them. A licensed TallyPrime has no such limit.

### Step 3: Install the AI model (Ollama + Ministral)
1. Download and install **Ollama** from [ollama.com](https://ollama.com).
2. Open **PowerShell** and run:
   ```powershell
   ollama pull ministral-3:8b
   ```
   This downloads the model once (about 6 GB). After that it runs on your PC with no internet.

### Step 4: Install Entryloc
Run **Entryloc_0.1.0_x64-setup.exe** and follow the installer. It installs the app and its engine (the part that
reads statements, asks the AI and writes to Tally). You don't need Python or any other program for Entryloc itself.

### Step 5: (Developers only) running from the source code
If you build Entryloc from its code instead of the installer, see the developer guide
([DEVELOPER_GUIDE.md](DEVELOPER_GUIDE.md)).

### Step 6: Create the first user
The first time you open the app it asks you to **set up Entryloc**: enter your name (as it should appear on
reviews and approvals), a user name and a password of at least 8 characters. Users and passwords are kept on
this PC only.

Everyone who uses Entryloc signs in with their own user. To add a colleague, click your name (top right) →
**Users on this PC** → **Add a user**.

---

## 3. Every time you use Entryloc
1. Open **TallyPrime** and load the client's company and its copy.
2. Open the **Entryloc** app (it starts its engine by itself) and **sign in**.
   Your data (clients, statements, the activity log) is saved on this PC in `%LOCALAPPDATA%\Entryloc\data`.
   Back that folder up like your Tally data.
3. Choose the books you're working on: **TallyPrime** or **QuickBooks**. The app then shows that software's
   clients only. Use **Switch** at the top of the side bar to change.

Entryloc signs you out after 15 minutes without use, and when you close the app, so nobody else at the PC can see
client data. Sign out yourself with **Sign out** (top right).

The bar at the bottom of the app shows what's working:

| Light | Meaning |
|---|---|
| **Engine running** | The app can reach the engine. If not, the app shows the command to start it. |
| **Model** | The AI model is answering. If it says *not reachable*, start Ollama. Mapping waits until it answers. |
| **TallyPrime** | TallyPrime is open with connectivity on. Needed to read ledgers and write entries. |
| **Activity log intact** | Nobody has changed or deleted the record of what happened. |

---

## 4. Your first statement, step by step

### 4.1 Sign in as yourself
Every review and approval is recorded in the activity log under the name of the user who is signed in, shown at
the top right. So each person signs in with their own user, never someone else's.

### 4.2 Add the client
1. Open **Clients & ledgers** → **+ Add client**.
2. Enter the **company name in TallyPrime** (exactly as Tally shows it) and the **copy company** you made in
   step 2.
3. Choose how Entryloc numbers vouchers: the **next free number** in each voucher type, or a **batch pattern**
   like `EL/12/3` (statement 12, line 3), which makes every entry Entryloc made easy to find in Tally.

### 4.3 Read the client's ledgers
With the client's company open in TallyPrime, press **Read from Tally**. This only reads; it changes nothing in
Tally. (You can also upload a ledger list as CSV or Excel.)

### 4.4 Upload the bank statement
1. Open **Statements**.
2. Choose the bank's **CSV or Excel** export (PDF isn't supported yet) and the **bank ledger in Tally** it
   belongs to.
3. Press **Upload and map**.

Entryloc checks the statement first: it finds the header row, joins narrations that wrap onto two lines, and
checks every running balance. Then the AI suggests a ledger for each line. This runs in the background and you
get a notification when it's done; you can open what's mapped so far at any time.

### 4.5 Review the sheet
Each line shows the suggested ledger and where the suggestion came from:

- **Rule**: you decided a line like this before, so Entryloc applied your decision.
- **Name**: the ledger's name appears in the narration.
- **AI**: the model suggested it. Check these carefully.
- **No ledger: AI asked you**: the model wasn't sure and left the line for you.

The filters above the sheet (**To review**, **No ledger**, **New ledger**, **All**) help you work through it.

For each line, **Confirm** the suggestion or **Change ledger**. If no ledger fits, use **+ New ledger**: nothing
is created in Tally until you approve it.

Checks run on the whole sheet. **Errors** must be fixed before you can go on.

### 4.6 Write to the copy and check it in Tally
Press **Write to copy company**. Then open the copy in TallyPrime and look at the entries, as you would check
a junior's work.

If you change a line after this, the statement goes back to review and you write to the copy again.

### 4.7 Approve, then post to the real books
1. Press **Approve as *your name***.
2. Press **Post to real books** and confirm. Entryloc tells you how many vouchers it will post and to which
   company.

Done: the statement shows *Posted*, and every step is in the **Activity log**.

---

## 5. Entryloc learns from you
When you decide a line, Entryloc remembers it for that client. Next month, the same kind of line (the same
party, the same kind of payment) is mapped by that rule, without the AI. If you later choose a different ledger
for the same kind of line, Entryloc stops applying the rule and asks you again.

---

## 6. Ask Entryloc
Open **Ask Entryloc** to ask about the selected client in plain words, for example:

- *Which statements do we have, and how far is the review?*
- *How much was paid for electricity in March?*
- *Show the lines left for the CA.*
- *What has Entryloc learned for this client?*

It can also answer questions about setting up and using Entryloc from this guide, for example *Model not reachable, what do I do?* It **only reads**: it can't post, approve or change anything. Every answer
shows which statements it used (click to open them), and if it gives a figure that isn't in your data, it says
**Check these figures yourself**.

The first answer can take about a minute while the model gets ready; later ones are quicker.

---

## 6A. Audit mode: journal entry testing

Audit mode helps an audit team test a client's journal entries. It is **read-only**: Entryloc never writes to the
client's books in this mode. The tests are run by code, so the same data always gives the same result. The AI only
explains why an entry was flagged, in plain English; it can't change a result, and it never says an entry is fine.

**What it does**
1. **Load** the client's general ledger and trial balance (CSV or Excel files). Reading QuickBooks directly is on
   (read-only); reading TallyPrime directly shows as "coming soon" until it has passed its read-only check.
2. **Check completeness.** Entryloc rebuilds every account's closing balance from the opening balance and the
   journals and compares it with the client's trial balance. The tests only run once every account ties. If the
   books can't be shown complete you can still run them by giving a reason of at least 10 characters; the reason is
   recorded in the activity log and printed on the working paper.
3. **Set up.** Check the account classes (cash, revenue, suspense and so on; guessed ones are highlighted) and the
   test parameters (weekend days, bank holidays, the large-amount threshold).
4. **Run the tests.** There are 18 (JT01 to JT18): unbalanced journals, weekend and holiday entries, round amounts,
   period-end entries, entries made long after posting, unusual users, manual entries to revenue or cash, rarely
   used accounts, possible duplicates, missing descriptions, suspense accounts, numbering gaps, large amounts and
   cancelled or optional vouchers. A test that needs data the file doesn't have (for example entry dates) says so
   and doesn't run.
5. **Explain** (optional). The AI writes a short reason and the evidence an auditor would usually look at. Its text
   is checked by code first; text that gives a verdict, a web address or a figure that isn't in the data is withheld.
6. **Download the Excel working paper.** One sheet per test, the full population, the parameters used, fingerprints
   of the input and the results, and this run's activity log.

**Try it first.** Choose **Try the sample** to load a synthetic company (Northgate Trading Ltd) whose correct answers
are known. The run's **Check against expected results** panel shows whether Entryloc finds exactly the planted
exceptions. Files for the sample are in `src\ca_ai\samples\journal_testing\`. Every figure and name in them is made up.

**Your own check.** A firm should run the sample on its own PC before relying on the tests, keep the printout, and
agree the parameters (thresholds, holidays) with the engagement team. Entryloc doesn't need anyone's approval to run;
the firm decides whether the procedure is suitable for the engagement.

**Standards.** The revised ISA 240 applies to periods beginning on or after 15 December 2026 and expects auditors to
show that the complete set of journals was tested. In India, auditors follow ICAI's SAs, which take up the ISAs with a
delay; check whether the revised SA 240 is in force for your engagement. Entryloc's completeness check is good
practice either way. Entryloc supports the procedure; the audit firm remains responsible for it and for its conclusions.

**Good to know**
- Dates in a file are read as day-first, month-first or year-first by looking at the whole column; a column that mixes
  orders is refused, and an assumed order is shown on the preview.
- Money is kept exactly (no rounding errors) and a file with a row it can't read is not complete until you fix it.
- Audit mode is for the app only. The Claude plugin's access keys can't see it.

---

## 6B. Reconciliation: GST (India) and VAT (UK)

Reconciliation compares the books with what the tax authority's return or download says, and lists the differences. It is
a **report only**: Entryloc makes no entries in the books, and never sends anything to a supplier, the GST portal or HMRC.
Matching is done by code, so the same files always give the same result. The AI only explains differences in plain
English (and drafts a paragraph for a note to the supplier); it can't change a result.

**India: GSTR-2B against the purchase register**
1. Download GSTR-2B from the GST portal as **JSON** (Excel is read too, as a beta) and export the purchase register
   (CSV or Excel). Choose **Reconciliation → India GST** and upload both. Reading the purchase register straight from
   TallyPrime shows as "coming soon".
2. Every invoice and credit note lands in one group: **Matched**, **Amount differs**, **In books not in 2B** (input tax
   credit may be at risk), **In 2B not in books**, **Probable matches** (the number or date is written differently: a
   person confirms or rejects each), **GSTIN mismatch**, or a duplicate on either side. The amount tolerance defaults to 1.00.
3. **ITC at risk** adds the tax on invoices in the books that GSTR-2B doesn't show, the excess tax where the books claim
   more than GSTR-2B, and so on. Probable matches are listed separately until you decide them.
4. **Explain with AI** (optional) adds a short explanation to each difference and a draft note to the supplier with a
   Copy button. The draft is never sent. Download the **Excel report** for the file.
5. Only the B2B and credit/debit note sections of GSTR-2B are reconciled in this version; the others are counted and listed.

**UK: a VAT return against the ledger**
1. Choose **Reconciliation → UK VAT return**, give the period, the nine boxes (type them, or upload a CSV of box,value or
   HMRC's MTD JSON), and the ledger (QuickBooks, or an uploaded general ledger).
2. Entryloc checks the return's own arithmetic (box 3 = box 1 + box 2, box 5 = box 3 less box 4), works out boxes 1, 3, 4, 5,
   6 and 7 from the ledger's VAT account, and shows each box's difference. Boxes 6 and 7 differ legitimately (outside-scope
   items), so they are informational. Boxes 2, 8 and 9 (EU) are not compared. The standard (invoice) accounting basis is
   assumed: cash accounting and flat-rate schemes are not supported.
3. Payments to or from HMRC are left out. A journal that is both a sale and a purchase, or that touches the VAT account in some
   other way, is listed as **unclassified** and counted in no box. A sale that also moves stock and cost of sales is still a sale.
   Every run says the check is for the standard scheme only. A box left blank counts as not given; a negative box 5 is shown as a repayment.
   Change the **VAT accounts** if Entryloc picked the wrong ones; the figures are worked out again.

**Try it first.** **Try with sample data** loads Riverside Components Pvt Ltd (India) or Northgate Trading Ltd (UK), both
made up, with the answers known in advance. The **Check against expected results** panel shows whether Entryloc finds
exactly the planted cases. The files are in `src\ca_ai\samples\reconciliation\`.

**Good to know.** A GSTR-2B with no invoices, a negative amount, a missing GSTIN or date, or a Total row in the register is called out in the run's notes (a Total row is skipped, never read as an invoice). Money is kept exactly. A register row Entryloc can't read is listed and left out, never guessed.
The client's own GSTIN isn't stored, so check that the GSTR-2B belongs to the client. Reconciliation is for the app only;
the Claude plugin's access keys can't see it.

---

## 7. The AI model screen
**AI model** shows which model Entryloc uses and whether it's answering. You don't need to change anything here:
Entryloc comes set up for Ministral 3 8B. (Developers can switch to another model on this PC; see
[BRING_YOUR_OWN_MODEL.md](BRING_YOUR_OWN_MODEL.md).)

---

## 8. Your data
- Entryloc talks only to programs on this PC: the AI model and TallyPrime. (QuickBooks clients: Entryloc talks to
  Intuit's QuickBooks service, where those books are kept.)
- Clients, statements and the activity log are stored on this PC.
- Nothing is sent to Entryloc's makers.
- Signing in protects the app. It doesn't lock the data files: anyone who can open Entryloc's data folder in Windows
  can read them. Protect the PC with its own Windows password (and BitLocker, if you have it).

### QuickBooks clients
Choose **QuickBooks** after signing in. A QuickBooks client is added by picking a QuickBooks company already
connected on this PC. To connect one, press **Connect a QuickBooks company** in that window: Intuit's own sign-in
page opens in your browser; sign in, choose the company and click **Connect** (Entryloc never sees your QuickBooks
password). Sandbox companies only for now; the PC needs Entryloc's Intuit app keys (see the developer guide). Then:
1. **Clients & ledgers → Read from QuickBooks.** The client's chart of accounts becomes its ledger list.
2. Upload and review the statement as for a Tally client. Choose the client's bank account in QuickBooks.
3. **Check with QuickBooks.** Entryloc builds every entry against the client's QuickBooks accounts and lists any
   problem. Nothing is sent.
4. **Approve**, then **Post to QuickBooks.** Each line becomes a journal entry numbered `EL…`, and Entryloc reads it
   back from QuickBooks to confirm it. A line is never posted twice; if some fail, **Post the rest** sends only those.

Not supported yet: VAT codes on a line, and customers or suppliers on Accounts Receivable/Payable lines.

### Using Entryloc from Claude
A read-only Claude plugin can read Entryloc's data on this PC (clients, statements, checks, activity log). It can't
post, approve or change anything. To connect it: click your name (top right) → **Connected tools** → **Connect the
Claude plugin on this PC**. Revoke the key there at any time. What Claude reads is sent to Anthropic, Claude's maker,
so use it only where that's allowed for the client. ChatGPT and Grok connections are planned for later.

---

## 9. If something goes wrong

| What you see | What to do |
|---|---|
| *Entryloc's engine isn't answering* | Close Entryloc and open it again (it starts its engine by itself). If it stays, write to us with the file `%LOCALAPPDATA%\Entryloc\data\engine.log`. |
| **Model not reachable** | Start Ollama (open it from the Start menu). Check with `ollama list` that `ministral-3:8b` is there. |
| **Tally isn't reachable** | Open TallyPrime, check connectivity is on port 9000 (step 1), and close any message box in Tally's window. |
| *Read from Tally* finds no ledgers | Open the client's company in TallyPrime; the name in Entryloc must match Tally's exactly. |
| The statement shows import problems | Usually a missing or moved header row, or a balance that doesn't add up. Check the bank's export, or write to us with the problem shown. |
| Tally refuses a date | TallyPrime in educational mode only takes the 1st, 2nd and 31st of a month. |
| A warning about voucher numbering | The copy and the real company number vouchers differently. Make the copy match (step 2). |
| Forgot your password | Ask a colleague to sign in, click their name (top right) → **Users on this PC** → **New password** next to your name. If you're the only user, write to us. |
| *Too many wrong passwords* | Wait a minute, then try again. |
| *Your session ended* | You were signed out (15 minutes without use, or your password changed). Sign in again. |
| *Activity log: BROKEN* | Someone changed or deleted part of the record. Don't post until you know why; write to us. |

---

## 10. Help
Write to us for help with setup, or to tell us what was hard. Early users shape what we build next.
