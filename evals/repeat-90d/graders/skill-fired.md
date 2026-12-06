---
# Indicator only (excluded from the score in a with/without run): did the
# plugin's skill load for this prompt?
type: tool_used
tool: Skill
input_match: '"skill"\s*:\s*"(?:[\w-]+:)?ecom(?:-review)?"'
---
