// @vitest-environment node
import { expect, test, vi } from "vitest";
import { Api, ApiError } from "./client";

const session = { workshop_id: "w".repeat(16), token: crypto.randomUUID() };
const origin = "http://localhost";

test("send PNG bytes unchanged, authenticate private routes only and read card bytes", async () => {
  const calls: Request[] = [];
  const api = new Api(undefined, origin, async request => {
    calls.push(request);
    if (calls.length === 1) return Response.json(session, { status: 201 });
    if (request.url.includes("/cards/")) return new Response("card bytes");
    return Response.json({});
  });
  await api.open("  snow  ");
  await api.putPicture(new Blob([new Uint8Array([0, 255])]));
  await api.grant();
  await api.takeBack();
  await api.receipt();
  expect(await (await api.card("one")).text()).toBe("card bytes");
  await api.status();
  await api.numbers();
  expect(await calls[0]!.json()).toEqual({ sender_name: "  snow  " });
  expect(calls[1]!.headers.get("Content-Type")).toBe("image/png");
  expect([...new Uint8Array(await calls[1]!.arrayBuffer())]).toEqual([0, 255]);
  expect(await calls[3]!.json()).toEqual({});
  expect(calls[5]!.url).toBe(api.cardUrl("one"));
  expect(calls.map(r => r.method)).toEqual(["POST","POST","POST","POST","GET","GET","GET","GET"]);
  for (const [i, request] of calls.entries()) {
    expect(request.url.includes(session.token)).toBe(false);
    const privateRoute = i > 0 && i < 6;
    expect(request.headers.get("Authorization") === "Bearer " + session.token).toBe(privateRoute);
  }
});

test("map server and network failures to public errors", async () => {
  const body = { error: "card", fix: "Choose a released card in this workshop." };
  const fetch = vi.fn().mockResolvedValueOnce(Response.json(body, { status: 404 }))
    .mockRejectedValue(new Error("private detail"));
  const api = new Api(session, origin, fetch);
  await expect(api.card("missing")).rejects.toMatchObject({ status: 404, ...body });
  await expect(api.status()).rejects.toBeInstanceOf(ApiError);
  await expect(api.open()).rejects.toMatchObject({ status: 0, error: "network" });
});

test("approve only the request id in the current workshop", async () => {
  const calls: Request[] = [];
  const api = new Api(session, origin, async request => {
    calls.push(request);
    return Response.json({ approved: true });
  });
  expect(await api.approve("request_1")).toEqual({ approved: true });
  const req = calls[0]!;
  expect(req.method).toBe("POST");
  expect(req.url).toBe(origin + "/v1/workshops/" + session.workshop_id + "/approve");
  expect(req.headers.get("Authorization") === "Bearer " + session.token).toBe(true);
  expect(req.headers.get("Content-Type")).toBe("application/json");
  expect(await req.json()).toEqual({ request: "request_1" });
});
