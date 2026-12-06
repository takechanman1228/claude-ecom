---
# Indicator only: the skill should not load for a concept question. Passing
# means it stayed out of the way.
type: tool_used
tool: Skill
input_match: '"skill"\s*:\s*"(?:[\w-]+:)?ecom(?:-review)?"'
min: 0
max: 0
arm: with-only
---
