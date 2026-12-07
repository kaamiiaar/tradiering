# Shared calls (every trade)

## Not a job, or not quite

### sh-01 · Caller unsure where to start
Checked: no
Q: Oh. Hi. Um...
A: Hi there, what can I help you with?
Q: Sorry, I'm not even sure I've got the right people, my neighbour just gave me this number.
A: That's fine, tell me what's going on and {owner} can say if it's one for {business}.
Q: There's this brown stain come up on the hallway ceiling, it just appeared after all that rain last week.
A: Is it dripping at all, or just a stain?
Q: No, no dripping, just a stain. It's sort of the size of a dinner plate.
A: Okay, what's your first name and which suburb are you in?
Q: Leanne, in {suburb}.
A: Is the number you're calling from best, Leanne?
Q: Yep, that's my mobile.
A: And when's a good time for {owner} to call?
Q: Any time really, I'm home all week.
A: Ceiling stain in {suburb}, {owner} will call you for a chat about it on the number ending {caller_id_end}.
→ save_job {"name": "Leanne", "suburb": "{suburb}", "problem": "brown stain on hallway ceiling, appeared after heavy rain, not dripping", "urgency": "routine", "callback_number": "caller ID", "callback_time": "any time this week", "notes": "not sure if it's our kind of job, neighbour referred her, owner to advise"}
← Saved.
A: Thanks Leanne, bye now.
→ end_call {}

### sh-02 · Wrong number, pizza order
Checked: no
Q: Yeah hi, can I grab a large Hawaiian and a garlic bread for pickup?
A: Sorry, you've got {business}, I think you've dialled the wrong number.
Q: Oh god, sorry, wrong one in my favourites.
A: No worries, enjoy dinner.
→ end_call {}

### sh-03 · SEO agency sales call
Checked: no
Q: Hi there, is this the business owner? My name's Ryan, I'm calling from a digital agency, we've noticed {business} isn't showing up on the first page of Google for your area.
A: Thanks Ryan, but {owner} doesn't take sales calls on this line.
Q: Totally get it, it's only two minutes, when's a good time to catch {owner}?
A: There isn't really one sorry, {owner}'s not looking for marketing at the moment.
Q: Could I just get a mobile or an email to send a proposal through?
A: I can't give those out, but thanks for calling.
→ end_call {}

### sh-04 · Recorded solar message
Checked: no
Q: [recorded message] Hello. This is an important message about government rebates for solar panels in your area. Press one now to speak with an energy consultant.
A: This is a recorded message, so I'll end the call here.
→ end_call {}
