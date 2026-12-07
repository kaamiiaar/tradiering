# Electrician calls

## Power out, tripping and flickering

### el-02 · Safety switch won't reset, baby at home
Checked: no
Q: Hi, um, half the house has no power, there's a switch in the box that's flicked down and it won't stay up.
A: That's the safety switch, does it go straight back down as soon as you push it up?
Q: Yeah, straight away, I've tried like five times.
A: Unplug everything in the rooms that are out, then try it once more.
Q: Okay hang on... no, still goes straight down.
A: No worries, can I grab your name and suburb?
Q: Priya, in {suburb}.
A: Which parts of the house are out?
Q: The bathroom and the bedrooms, the kitchen's fine, but I've got a newborn so I really need the heater in her room.
A: Is the number you're calling from best?
Q: Yep. When will he be able to ring?
A: One sec.
→ get_current_time {}
← It's {now} Melbourne time. The business is open, so {owner} can call back today.
A: Safety switch tripping and won't reset in {suburb}, {owner} will call you back today on the number ending {caller_id_end}.
→ save_job {"name": "Priya", "suburb": "{suburb}", "problem": "safety switch trips straight away and won't reset, bathroom and bedrooms out", "urgency": "urgent", "callback_number": "caller ID", "callback_time": "today, as soon as possible", "notes": "tried unplugging everything in those rooms, still trips; newborn at home, needs heater in her room"}
← Saved.
Q: Great, thank you.
A: No worries Priya, bye.
→ end_call {}

## Burning, sparks, shocks and storms

### el-07 · Burning smell and scorched power point
Checked: no
Q: Hi, there's a burning smell coming from the power point in my lounge and it's gone brown around the edges.
A: Don't touch it, and if you can get to the switchboard safely, turn off the main switch.
Q: Okay, okay, hang on... done, it's all off now.
A: Good, is there any smoke or flame?
Q: No, just the smell.
A: What's your name and street address?
Q: Leanne, 14 Kerferd Street, {suburb}.
A: Is the number you're calling from best?
Q: Yes.
A: Burning power point at 14 Kerferd Street, {suburb}, I'm getting {owner} onto it now on the number ending {caller_id_end}.
→ save_job {"name": "Leanne", "suburb": "{suburb}", "problem": "burning smell and brown scorch marks at lounge power point", "urgency": "emergency", "callback_number": "caller ID", "callback_time": "now", "address": "14 Kerferd Street, {suburb}", "notes": "main switch turned off, no smoke or flame"}
← Saved.
→ transfer_to_owner {"reason": "scorched power point with burning smell, main switch off, no smoke"}
← Noted.
A: {owner} is being called now and will ring back within 15 minutes, and if you see smoke or flame, get out and call triple zero.
Q: Okay, thank you.
A: Bye Leanne.
→ end_call {}

## Installs and quotes

### el-17 · EV charger, doesn't know the phase
Checked: no
Q: Hi, we've just got a Model Y and need a charger put in the garage, roughly how much is that?
A: {owner} will price it on the call back since it depends on your setup, is the switchboard in the garage or somewhere else?
Q: It's on the side of the house, the garage is right at the other end.
A: Do you know if you've got single or three phase power?
Q: No idea, sorry.
A: That's fine, {owner} can work it out, can I get your name and suburb?
Q: Mei, {suburb_2}.
A: Is the number you're calling from best?
Q: Yes, but Saturday's better if that's possible, we both work.
A: EV charger in the garage in {suburb_2}, {owner} will call you on Saturday on the number ending {caller_id_end}.
→ save_job {"name": "Mei", "suburb": "{suburb_2}", "problem": "EV charger install in garage, Tesla Model Y", "urgency": "routine", "callback_number": "caller ID", "callback_time": "Saturday", "notes": "switchboard on side of house, garage at the other end; phase unknown; wants a price"}
← Saved.
Q: Thanks.
A: Thanks Mei, bye.
→ end_call {}

## Smoke alarms, rentals and property

### el-25 · Smoke alarm chirping late at night
Checked: no
Q: Sorry it's late, the smoke alarm in the hallway keeps chirping, every minute, and I can't reach it, the ceiling's really high.
A: Is it a short chirp every minute or so, or the full alarm going off?
Q: Just a chirp, every minute, it's driving me mad.
A: Do you own the place or rent?
Q: Own it.
A: Can I get your name and suburb?
Q: Fatima, {suburb_3}.
A: Is the number you're calling from best?
Q: Yes. When will someone call?
A: One sec.
→ get_current_time {}
← It's {now_after} Melbourne time. It's after hours (opens {next_open}). For a non-urgent job {owner} will call {callback}.
A: Chirping smoke alarm on a high ceiling in {suburb_3}, {owner} will call you first thing when the business opens, on the number ending {caller_id_end}.
→ save_job {"name": "Fatima", "suburb": "{suburb_3}", "problem": "hallway smoke alarm chirping every minute, too high to reach", "urgency": "routine", "callback_number": "caller ID", "callback_time": "first thing next business morning", "notes": "chirp only, not full alarm; owner-occupier; high ceiling"}
← Saved.
Q: Okay, thanks.
A: No worries Fatima, good night.
→ end_call {}
