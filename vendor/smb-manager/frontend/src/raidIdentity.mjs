const MD_DEVICE_PATH = /^\/dev\/md(?:[0-9]+|\/[A-Za-z0-9_.:-]+)$/;

export function resolveLiveRaidArray(raidArrays, expectedUuid) {
  if (!Array.isArray(raidArrays) || typeof expectedUuid !== "string" || !expectedUuid) {
    throw new Error("Не удалось определить RAID-массив: обновите инвентаризацию");
  }

  const matches = raidArrays.filter((item) =>
    item && item.uuid === expectedUuid
  );
  if (matches.length !== 1) {
    throw new Error(
      matches.length === 0
        ? "RAID-массив больше не найден в актуальной инвентаризации"
        : "UUID RAID-массива неоднозначен в актуальной инвентаризации"
    );
  }

  const array = matches[0];
  if (typeof array.device !== "string" || !MD_DEVICE_PATH.test(array.device)) {
    throw new Error("Актуальная инвентаризация вернула некорректный путь RAID-устройства");
  }

  return array;
}
