import { createInterface } from "node:readline";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const modules = resolve(process.argv[2], "node_modules", "@earendil-works");
const { Agent } = await import(pathToFileURL(resolve(modules, "pi-agent-core/dist/index.js")));
const { streamSimple } = await import(
  pathToFileURL(resolve(modules, "pi-ai/dist/api/openai-responses.js"))
);
const input = createInterface({ input: process.stdin });
const lines = input[Symbol.asyncIterator]();

function emit(message) {
  process.stdout.write(JSON.stringify(message) + "\n");
}

async function receive() {
  const { value, done } = await lines.next();
  if (done) throw new Error("SuperNav closed the Pi bridge");
  return JSON.parse(value);
}

async function exchange(message) {
  emit(message);
  return receive();
}

const actualObservation = new Set([
  "hab_init_scene", "hab_turn", "hab_visual_point_navigate", "hab_local_navigate",
]);

function keepCurrentImages(messages) {
  let actual = -1;
  let preview = -1;
  for (const [index, message] of messages.entries()) {
    if (message.role !== "toolResult" || !message.content.some(part => part.type === "image")) {
      continue;
    }
    if (actualObservation.has(message.toolName)) {
      actual = index;
      preview = -1;
    } else if (message.toolName === "hab_world_model") {
      preview = index;
    }
  }
  return messages.map((message, index) => {
    if (message.role !== "toolResult" || index === actual || index === preview) return message;
    return { ...message, content: message.content.filter(part => part.type !== "image") };
  });
}

try {
  const setup = await receive();
  let closed = false;
  const tools = setup.tools.map(schema => ({
    name: schema.name,
    label: schema.name,
    description: schema.description,
    parameters: schema.parameters,
    async execute(_id, args) {
      const result = await exchange({ type: "tool", name: schema.name, arguments: args });
      closed = result.closed;
      return { content: result.content, details: undefined, isError: result.isError };
    },
  }));
  const agent = new Agent({
    initialState: {
      tools,
      model: {
        id: setup.model,
        name: setup.model,
        api: "openai-responses",
        provider: "openai",
        baseUrl: setup.baseUrl,
        reasoning: true,
        input: ["text", "image"],
        cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
        contextWindow: 128000,
        maxTokens: 8192,
        compat: { supportsMaxOutputTokens: false, supportsLongCacheRetention: false },
      },
      thinkingLevel: setup.thinking,
    },
    identity: { attribution: null },
    toolExecution: "sequential",
    transformContext: async messages => keepCurrentImages(messages),
    streamFn: (model, context, options) => streamSimple(model, context, {
      ...options,
      apiKey: "local-pi-bridge",
      maxRetries: 0,
      onPayload: payload => ({
        ...payload,
        ...(closed ? { tools: [] } : {}),
        parallel_tool_calls: false,
      }),
      fetch: async (url, init) => {
        const request = new Request(url, init);
        const response = await exchange({ type: "model", body: await request.text() });
        return new Response(response.body, {
          status: response.status,
          headers: { "Content-Type": response.contentType },
        });
      },
    }),
  });
  agent.subscribe(event => {
    if (event.type === "message_end" && event.message.role === "assistant") {
      for (const part of event.message.content) {
        if (part.type === "text") emit({ type: "assistant_text", text: part.text });
      }
    }
  });
  await agent.prompt(setup.prompt);
  if (agent.state.errorMessage) throw new Error(agent.state.errorMessage);
} catch (error) {
  emit({ type: "error", message: error.message });
  process.exitCode = 1;
} finally {
  input.close();
}
