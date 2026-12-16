# How Entryloc works
Entryloc turns a client's bank statement into Tally entries. The AI model suggests a ledger for each line, code
builds the entries and checks them, the entries go to a copy of the client's company in Tally first, and nothing
reaches the real books until a person approves. The steps: import the statement, let the model map it, review
the sheet, post to the copy company, approve, then post to the real books.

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

# Which AI model is used, and where it runs
By default Entryloc uses Ministral 3 8B through Ollama, running on this PC. The AI model screen shows the model in
use and whether it is answering, and lets you switch to another model on any model server on this PC (Ollama,
llama.cpp, LM Studio, vLLM, LocalAI). Model servers on other computers are refused. On a PC without a graphics card
an answer can take from several seconds to a minute.

# Cloud AI (Claude, ChatGPT, Grok)
Connecting cloud AI services such as Claude, ChatGPT or Grok is planned, as a choice for offices that prefer
convenience, with the local model as a fail-safe. It is not available yet: today every model runs on this PC and
client data does not leave the office.

# Privacy
Entryloc talks only to programs on this PC: the AI model server and TallyPrime. The database and the activity log
are stored on this PC. Nothing is sent to the makers of Entryloc.

# Asking Entryloc (this chat)
The chat answers questions about the client's statements, entries, ledger totals, learned rules and the activity
log, and about how the app works. It only reads: it cannot post, approve or change anything. Numbers in its
answers come from the database through tools, and figures it could not find in the data are flagged.

# Import jobs
An import job lets the model work a Tally import sheet into the copy company with no one in between; the CA then
approves it for the real books. The engine supports it; its screen in the app is not built yet.
