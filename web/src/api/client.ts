import createClient from "openapi-fetch";
import type { components, paths } from "./schema";

function apiOrigin(value: string | undefined) {
  if (value === undefined) return undefined;
  // Check the raw text too. URL normalizes empty queries and dot paths away.
  const secure = /^https:\/\/[^/?#@\\\s]+$/.test(value) && !value.endsWith(":");
  const local = /^http:\/\/127\.0\.0\.1:\d+$/.test(value);
  if ((secure || local) && URL.canParse(value)) return new URL(value).origin;
  throw new Error("Set the API origin to an HTTPS host without a path or trailing slash.");
}

const configuredOrigin = apiOrigin(import.meta.env.VITE_SAY_UNCHEESE_API_ORIGIN);

export type Workshop = components["schemas"]["Workshop"];
export type Receipt = components["schemas"]["Receipt"] & Record<string, unknown>;

export class ApiError extends Error {
  constructor(readonly status: number, readonly error: string, readonly fix: string) {
    super(fix);
  }
}

type Result<T> = { response: Response; data?: T; error?: unknown };

async function read<T>(send: () => Promise<Result<T>>): Promise<NonNullable<T>> {
  try {
    const { response, data, error } = await send();
    if (response.ok && data != null) return data;
    if (error && typeof error === "object" && "error" in error && "fix" in error &&
        typeof error.error === "string" && typeof error.fix === "string") {
      throw new ApiError(response.status, error.error, error.fix);
    }
    throw new ApiError(response.status, "response", "Try the request again.");
  } catch (error) {
    if (error instanceof ApiError) throw error;
    throw new ApiError(0, "network", "Check your connection and try again.");
  }
}

export class Api {
  private readonly client;

  constructor(
    public workshop?: Workshop,
    private readonly origin = configuredOrigin ?? location.origin,
    fetch: (request: Request) => Promise<Response> = request => globalThis.fetch(request),
  ) {
    this.client = createClient<paths>({ baseUrl: origin, fetch });
  }

  private access() {
    if (!this.workshop) throw new ApiError(401, "Invalid session", "Open a workshop first.");
    const { workshop_id: id, token } = this.workshop;
    return { params: { path: { id } }, headers: { Authorization: "Bearer " + token } };
  }

  async open(senderName?: string) {
    this.workshop = await read(() => this.client.POST("/v1/workshops", {
      body: { sender_name: senderName },
    }));
    return this.workshop;
  }

  putPicture(png: Blob) {
    return read(() => {
      const access = this.access();
      return this.client.POST("/v1/workshops/{id}/picture", {
        ...access,
        headers: { ...access.headers, "Content-Type": "image/png" },
        // OpenAPI types binary as string. The serializer sends the original bytes.
        body: png as unknown as string,
        bodySerializer: () => png,
      });
    });
  }

  grant() {
    return read(() => this.client.POST("/v1/workshops/{id}/grant", { ...this.access(), body: {} }));
  }

  approve(request: string) {
    return read(() => this.client.POST("/v1/workshops/{id}/approve", {
      ...this.access(), body: { request },
    }));
  }

  takeBack() {
    return read(() => this.client.POST("/v1/workshops/{id}/takeback", { ...this.access(), body: {} }));
  }

  receipt(): Promise<Receipt> {
    return read(() => this.client.GET("/v1/workshops/{id}/receipt", this.access()));
  }

  cardUrl(cardId: string) {
    const { id } = this.access().params.path;
    return this.origin + "/v1/workshops/" + encodeURIComponent(id) + "/cards/" + encodeURIComponent(cardId);
  }

  card(cardId: string): Promise<Blob> {
    return read(() => {
      const { params, headers } = this.access();
      return this.client.GET("/v1/workshops/{id}/cards/{card}", {
        headers, params: { path: { ...params.path, card: cardId } }, parseAs: "blob",
      });
    });
  }

  events(after: number, signal: AbortSignal): Promise<ReadableStream<Uint8Array>> {
    return read(() => {
      const { params, headers } = this.access();
      return this.client.GET("/v1/workshops/{id}/events", {
        headers, params: { ...params, query: { after, wait: 20 } }, signal, parseAs: "stream",
      });
    });
  }

  status() {
    return read(() => this.client.GET("/status.json"));
  }

  numbers() {
    return read(() => this.client.GET("/numbers.json"));
  }
}
