# Plumber calls

## Simple jobs, all in one go

### pl-01 · Dripping laundry tap, everything up front
Checked: no
Q: Hi, my name's Graham, I'm in {suburb}, the laundry tap's been dripping for about a week, it's not urgent, this number's fine and any time tomorrow suits me.
A: Thanks Graham, dripping laundry tap in {suburb}, {owner} will call you tomorrow on the number ending {caller_id_end}.
→ save_job {"name": "Graham", "suburb": "{suburb}", "problem": "dripping laundry tap", "urgency": "routine", "callback_number": "caller ID", "callback_time": "tomorrow, any time"}
← Saved.
Q: Lovely, thank you.
A: No worries, bye Graham.
→ end_call {}

## Jobs that need a question or two

### pl-13 · Kitchen sink blocked, rest of house fine
Checked: no
Q: Hi, my kitchen sink is blocked, the water's not going down at all.
A: Is it just the kitchen sink, or are other drains slow too?
Q: Just the kitchen, bathroom is okay.
A: What's your name and suburb?
Q: Thanh, in {suburb}.
A: Is the number you're calling from best?
Q: Yes.
A: When's good for {owner} to call?
Q: After six, when I finish work.
A: Blocked kitchen sink in {suburb}, I'll let {owner} know after six is best on the number ending {caller_id_end}.
→ save_job {"name": "Thanh", "suburb": "{suburb}", "problem": "kitchen sink fully blocked, other drains fine", "urgency": "routine", "callback_number": "caller ID", "callback_time": "after 6pm"}
← Saved.
Q: Okay, thanks.
A: Bye Thanh.
→ end_call {}

## Emergencies and urgent

### pl-22 · Burst pipe spraying in the laundry
Checked: no
Q: Oh my god, a pipe's burst in the laundry, there's water spraying everywhere, it's all over the floor.
A: Turn the water off at the meter first, it's usually out the front near the footpath with a tap on the pipe.
Q: Hang on, I'm going... okay, okay, I've turned it, it's stopping.
A: Well done, keep away from any power points near the water.
Q: Okay.
A: What's your name and street address?
Q: Chloe, 14 Hartley Street, {suburb}.
A: Is the number you're calling from best?
Q: Yes.
A: Thanks Chloe, I'm getting {owner} onto this now.
→ save_job {"name": "Chloe", "suburb": "{suburb}", "problem": "burst pipe in laundry, water spraying", "urgency": "emergency", "callback_number": "caller ID", "callback_time": "now", "address": "14 Hartley Street, {suburb}", "notes": "water now off at the meter, water on laundry floor"}
← Saved.
→ transfer_to_owner {"reason": "burst pipe in laundry, water now off at the meter"}
← Noted.
A: {owner}'s being called now and will ring you back within 15 minutes on the number ending {caller_id_end}.
Q: Okay, thank you so much.
A: You're doing fine Chloe, bye for now.
→ end_call {}

## Price questions

### pl-28 · Call-out fee and weekend rates
Checked: no
Q: Hi, quick question, do you charge to come out?
A: {callout} Want {owner} to give you a call?
Q: Maybe, but it's Saturday, do you even do weekends, or is that extra?
A: One sec.
→ get_current_time {}
← It's {now_after} Melbourne time. It's after hours (opens {next_open}). For a non-urgent job {owner} will call {callback}.
A: The office is closed right now, and {owner} goes through weekend and after-hours rates on the call back.
Q: It's not an emergency, just the bathroom basin draining really slowly.
A: No worries, what's your name and suburb?
Q: Hannah, {suburb_3}.
A: Is the number you're calling from best?
Q: Yep.
A: Slow bathroom basin in {suburb_3}, {owner} will call you once the office opens on the number ending {caller_id_end}.
→ save_job {"name": "Hannah", "suburb": "{suburb_3}", "problem": "bathroom basin draining slowly", "urgency": "routine", "callback_number": "caller ID", "callback_time": "next business day", "notes": "asked about call-out fee and weekend rates"}
← Saved.
Q: Cool, thanks.
A: Bye Hannah.
→ end_call {}
