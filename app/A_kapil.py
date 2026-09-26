

import os
from anthropic import Anthropic

# The client reads ANTHROPIC_API_KEY from the environment by default,
# but you can also pass it explicitly.
client = Anthropic(
    api_key=os.environ.get("Kapil-API"),
)

message = client.messages.create(
    model="claude-sonnet-5",   # or "claude-opus-4-8", "claude-haiku-4-5-20251001"
    max_tokens=1024,
    messages=[
        {"role": "user", "content": "Hello, Claude"}
    ],
)

# message.content is a list of content blocks (usually one text block)
print(message.content[0].text)