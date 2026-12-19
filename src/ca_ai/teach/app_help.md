# How Entryloc works
Entryloc turns a client's bank statement into Tally entries. The AI model suggests a ledger for each line, code
builds the entries and checks them, the entries go to a copy of the client's company in Tally first, and nothing
reaches the real books until a person approves. The steps: import the statement, let the model map it, review
the sheet, post to the copy company, approve, then post to the real books. QuickBooks clients work the same way,
except that Entryloc checks the entries with QuickBooks instead of a copy company (see QuickBooks clients).

# Importing a bank statement
Open Statements, pick the client, choose the bank ledger and upload the bank's CSV or Excel export. Entryloc finds
the header row, joins narrations that wrap onto two lines, and checks every running balance. Problems it finds are
listed with the statement. PDF statements are not supported yet. The client's ledger list must be loaded first.

# The review sheet
Each statement line shows the ledger Entryloc suggests and where the suggestion came from: a learned rule, a ledger
name found in the narration, or the AI model. Lines the model was unsure about are left for the CA ("ASK CA").
Change any ledger, then mark lines reviewed. Checks run on the whole sheet: errors must be fixed before posting.

# The copy company and posting
Entries are posted first to the copy company (also called the shadow company), so the CA can see them in Tally
without touching the real books. After checking the copy, the CA approves the statement and then posts it to the
real books, confirming once more. Every step is written to the activity log.

# New ledgers
If no ledger in the list fits, the model can propose a new ledger with a group. A proposal is never created on its
own: the CA approves it (and can rename it or change its group) or rejects it. Approved ledgers are created in the
copy company first, then in the real books.

# What Entryloc learns
When the CA decides a line, that decision becomes a rule for similar narrations of that client, so the next
statement is mapped by code instead of the model. If the CA later picks a different ledger for the same kind of
line, the rule is marked as a conflict and those lines go to the model and the CA again. Rules can be forgotten.
Each decision is also kept as an example the model sees next time.

# Voucher numbers
The CA chooses how vouchers are numbered for each client: the next free number in each voucher type's series, or a
batch pattern like EL/12/3 (statement 12, line 3), which makes every entry Entryloc made easy to find in Tally. The
copy company must number vouchers the same way as the real books.

# The activity log
Every AI step, review, approval and posting is written to the activity log on this PC. Each entry is chained to the
one before it with a hash, so a change to an old entry shows up as a broken chain.

# Reconciliation (GST and VAT)
Reconciliation compares the books with the tax return and lists the differences. It is a report only: Entryloc makes no
entries and sends nothing to a supplier, the GST portal or HMRC. Choose Reconciliation in the menu. India: upload GSTR-2B
(JSON from the GST portal, or Excel as a beta) and the purchase register; each invoice is matched, differs in amount, is in
the books but not in 2B (input tax credit may be at risk), is in 2B but not in the books, or is a probable match that a
person confirms or rejects. UK: give the VAT return's nine boxes and the ledger (QuickBooks or an uploaded general ledger);
Entryloc checks the return's arithmetic and compares boxes 1, 3, 4, 5, 6 and 7 with the VAT account. The AI only explains
differences and drafts a note to the supplier that is never sent. Try with sample data shows how it works. Reconciliation
isn't available to the Claude plugin.

# Audit mode (journal testing)
Audit mode tests a client's journal entries for an audit team. It only reads: Entryloc never writes to the client's
books in this mode. Choose Audit mode in the menu, upload the client's general ledger and trial balance (CSV or Excel)
and press Load and check completeness. Entryloc rebuilds every account's closing balance from the opening balance and
the journals and compares it with the trial balance. Only when everything ties do the 18 tests run, unless you give a
reason (at least 10 characters), which is recorded. The tests are run by code, not by the AI, so the same data always
gives the same result. After the tests, Explain exceptions with AI writes a short reason for each flagged entry; its
text is checked by code and never changes a result. The Working paper tab downloads an Excel file with a sheet per
test. Try the sample shows a made-up company whose correct answers are known. Reading TallyPrime and QuickBooks
directly is coming soon. Audit mode isn't available to the Claude plugin.

# Which AI model is used, and where it runs
By default Entryloc uses Ministral 3 8B through Ollama, running on this PC. The AI model screen shows the model in
use and whether it is answering, and lets you switch to another model on any model server on this PC (Ollama,
llama.cpp, LM Studio, vLLM, LocalAI). Model servers on other computers are refused. On a PC without a graphics card
an answer can take from several seconds to a minute.

# QuickBooks clients
Choose QuickBooks after signing in. To add a client, press Add client; if its QuickBooks company isn't connected yet,
press Connect a QuickBooks company, sign in on Intuit's page in the browser, choose the company and click Connect.
Entryloc never sees the QuickBooks password. Then press Read from QuickBooks on Clients & ledgers: the client's chart of accounts
becomes its ledger list (inactive accounts are left out). Import and review statements as for a Tally client. Then
press Check with QuickBooks: Entryloc builds every entry against the client's QuickBooks accounts and lists any
problem, but sends nothing. After you approve, Post to QuickBooks creates one journal entry per line, numbered EL
followed by a code for this PC, the statement and the line, and reads each one back to confirm it. A line is never
posted twice: if some lines fail, the others are kept and Post the rest sends only what is missing. For now Entryloc
works with Intuit's test (sandbox) companies only. Not supported yet: VAT codes on a line, and customers or
suppliers on Accounts Receivable or Accounts Payable lines (the check tells you which lines need them).

# Claude, ChatGPT and Grok
Claude: a read-only Claude plugin can read this PC's Entryloc data (clients, statements, checks, activity log). It
can't post, approve or change anything. To connect it, click your name (top right), then Connected tools, then
Connect the Claude plugin on this PC; you can revoke the key there at any time. What Claude reads is sent to
Anthropic, the company that makes Claude, so use it only where that's allowed for the client. ChatGPT and Grok
connections are planned for later. The AI that maps statement lines is always the model on the AI model screen.

# Privacy
Entryloc talks only to programs on this PC: the AI model server and TallyPrime. QuickBooks clients are the
exception: their books live in Intuit's QuickBooks, so Entryloc talks to QuickBooks for them. If you connect the
Claude plugin, what Claude reads goes to Anthropic. The database and the activity log are stored on this PC.
Nothing is sent to the makers of Entryloc.

# Asking Entryloc (this chat)
The chat answers questions about the client's statements, entries, ledger totals, learned rules and the activity
log, and about how the app works. It only reads: it cannot post, approve or change anything. Numbers in its
answers come from the database through tools, and figures it could not find in the data are flagged.

# Import jobs
An import job lets the model work a Tally import sheet into the copy company with no one in between; the CA then
approves it for the real books. The engine supports it; its screen in the app is not built yet.
