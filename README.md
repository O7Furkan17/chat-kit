# chat-kit

Reusable building blocks for streaming chat applications.

Every chatbot needs the same core: conversations, live streaming, a timeline,
a message box. chat-kit provides that core once, so each new chatbot only
writes what makes it different: its prompts, its tools and its UI cards.

## Packages

| Path                | Package            | Purpose                                                         |
| ------------------- | ------------------ | --------------------------------------------------------------- |
| `typescript/core`   | `@chat-kit/core`   | Event model and timeline reducer, with no runtime dependencies  |
| `typescript/client` | `@chat-kit/client` | HTTP and streaming client for the chat server                   |
| `typescript/react`  | `@chat-kit/react`  | Ready-made chat components and hooks for React                  |
| `python`            | `chat-kit`         | Server core: conversations, turns, streaming and the agent loop |

## Status

chat-kit is in early development, and nothing is published yet. The wire
contract (`contract/`), `@chat-kit/core` and `@chat-kit/client` are written and
tested. The Python server and `@chat-kit/react` come next; for now the Python
package holds only the contract models.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
