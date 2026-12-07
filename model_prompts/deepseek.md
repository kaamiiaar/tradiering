# Prompt add-on for deepseek models, sent right after the receptionist prompt (providers.with_profile).
# Empty on purpose for now: everything shared lives in prompt.py. Only deepseek-family models get this file, so tuning it
# never changes another model. Lines starting with "#" are notes for people and are not sent. On a fallback turn the
# model that answers gets its own file. Check a change with a tools/compare.py run before and after.
