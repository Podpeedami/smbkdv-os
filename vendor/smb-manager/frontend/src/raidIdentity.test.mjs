import test from "node:test";
import assert from "node:assert/strict";
import { resolveLiveRaidArray } from "./raidIdentity.mjs";

const UUID = "b273ee32-178b-4ab2-be4b-457fe6b3af95";

test("resolves current md device by filesystem UUID, not stale rendered path", () => {
  const arrays = [{ device: "/dev/md127", uuid: UUID }];
  assert.deepEqual(resolveLiveRaidArray(arrays, UUID), arrays[0]);
});

test("supports mdadm named aliases in the live inventory", () => {
  const array = { device: "/dev/md/smbkdv:data", uuid: UUID };
  assert.equal(resolveLiveRaidArray([array], UUID).device, array.device);
});

test("rejects a missing array instead of submitting the stale device path", () => {
  assert.throws(
    () => resolveLiveRaidArray([], UUID),
    /больше не найден/
  );
});

test("rejects ambiguous UUID matches", () => {
  assert.throws(
    () => resolveLiveRaidArray([
      { device: "/dev/md126", uuid: UUID },
      { device: "/dev/md127", uuid: UUID }
    ], UUID),
    /неоднозначен/
  );
});

test("rejects malformed device paths", () => {
  assert.throws(
    () => resolveLiveRaidArray([{ device: "/dev/sda", uuid: UUID }], UUID),
    /некорректный путь/
  );
});
