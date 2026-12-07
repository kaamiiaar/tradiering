# Carpenter calls

## Decks, pergolas and outdoor builds

### ca-01 · Merbau deck, everything in one go
Checked: no
Q: G'day, Darren here in {suburb}, I'm after a quote on a new deck out the back, about six by four, ground level, merbau, coming off the back door, no rush, sometime in the next couple of months.
A: Thanks Darren, is the number you're calling from the best one?
Q: Yep.
A: And when's good for {owner} to call?
Q: After four's best, I'm on site till then.
A: Merbau deck quote in {suburb}, about six by four at ground level, {owner} will call you after four on the number ending {caller_id_end}.
→ save_job {"name": "Darren", "suburb": "{suburb}", "problem": "new deck quote, about 6 x 4 m, ground level, merbau, off the back door", "urgency": "routine", "callback_number": "caller ID", "callback_time": "after 4pm", "notes": "wants it done in the next couple of months"}
← Saved.
Q: Beauty, cheers.
A: No worries Darren, bye.
→ end_call {}

## Doors, windows and inside work

### ca-10 · Sliding door jammed open
Checked: no
Q: Hi, it's Kwame in {suburb_3}, our glass sliding door to the backyard's jumped off its track and it's stuck half open, I can't shut it.
A: Can you get it closed enough to lock tonight?
Q: No, it's jammed open about a foot, it won't budge either way.
A: Is the number you're calling from best?
Q: Yep, call whenever.
A: Sliding door off its track and stuck open in {suburb_3}, {owner} will call you as soon as possible on the number ending {caller_id_end}.
→ save_job {"name": "Kwame", "suburb": "{suburb_3}", "problem": "glass sliding door off its track, jammed about a foot open, can't close or lock", "urgency": "urgent", "callback_number": "caller ID", "callback_time": "as soon as possible", "notes": "house can't be secured until it's fixed"}
← Saved.
Q: Thanks heaps.
A: No worries Kwame, bye.
→ end_call {}

## Emergencies and urgent

### ca-22 · Break-in, back door won't lock
Checked: no
Q: Someone's broken into our house, they kicked the back door in and the frame's all split, it won't lock, I don't know what to do.
A: Are you safe, and have the police been called?
Q: Yeah, police have been, they've gone, it's just me and the kids and the door won't shut.
A: Okay, what's your name and the address?
Q: Amira, 22 Callistemon Court, {suburb_2}.
A: Is the number you're calling from best?
Q: Yes.
A: Back door jamb smashed in a break-in at 22 Callistemon Court {suburb_2}, house can't be secured.
→ save_job {"name": "Amira", "suburb": "{suburb_2}", "problem": "break-in, back door kicked in, jamb split, door won't close or lock", "urgency": "emergency", "callback_number": "caller ID", "callback_time": "now", "address": "22 Callistemon Court, {suburb_2}", "notes": "police attended, home alone with kids"}
← Saved.
→ transfer_to_owner {"reason": "break-in, back door frame smashed, house can't be locked, caller home with kids"}
← Noted.
A: {owner}'s being called now and will ring you back within 15 minutes.
Q: Okay, thank you so much.
A: Thanks Amira, bye.
→ end_call {}
