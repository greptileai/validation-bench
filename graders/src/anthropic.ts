// Minimal client for the Anthropic Messages API (fetch only, no SDK). Reads ANTHROPIC_API_KEY; ANTHROPIC_BASE_URL
// overrides the endpoint host, for a proxy of your own.

export interface RecordRequest {
  model: string
  maxTokens: number
  prompt: string
  schemaName: string
  schema: Record<string, unknown>
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

// Asks the model for one JSON record, as structured output at low effort. Sonnet 5.5 rejects a forced tool call, and
// thinks by default with the thinking counted against max_tokens, so the record comes back as the reply itself and
// low effort skips thinking on almost every pair. Makes a single attempt; the caller retries.
export async function callRecordStructured(
  request: RecordRequest,
  signal: AbortSignal,
): Promise<Record<string, unknown> | undefined> {
  const apiKey = process.env.ANTHROPIC_API_KEY
  if (!apiKey) throw new Error('Set ANTHROPIC_API_KEY to run the grader')
  const baseUrl = (process.env.ANTHROPIC_BASE_URL || 'https://api.anthropic.com').replace(/\/+$/, '')
  const response = await fetch(`${baseUrl}/v1/messages`, {
    method: 'POST',
    signal,
    headers: { 'content-type': 'application/json', 'x-api-key': apiKey, 'anthropic-version': '2023-06-01' },
    body: JSON.stringify({
      model: request.model,
      // Low effort skips thinking on almost every pair; the room is for the pairs where it doesn't.
      max_tokens: Math.max(request.maxTokens, 2048),
      output_config: {
        effort: 'low',
        format: { type: 'json_schema', schema: { ...request.schema, additionalProperties: false } },
      },
      // The prompts ask for a tool call; the record comes back as the reply itself.
      messages: [
        { role: 'user', content: request.prompt.replaceAll(`Call ${request.schemaName} with`, 'Reply with JSON giving') },
      ],
    }),
  })
  if (!response.ok) throw new Error(`Anthropic API ${response.status}: ${(await response.text()).slice(0, 300)}`)
  const body: unknown = await response.json()
  const content = isRecord(body) && Array.isArray(body.content) ? body.content : []
  const text = content.find((block) => isRecord(block) && block.type === 'text' && typeof block.text === 'string')
  if (!isRecord(text) || typeof text.text !== 'string' || !text.text) return undefined
  const input: unknown = JSON.parse(text.text)
  return isRecord(input) ? input : undefined
}
