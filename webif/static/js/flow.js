// Energy flow diagram of the GoodWe web interface: draws the SVG and keeps its values up to date.
const gwFlow = (function () {
  const SVG = 'http://www.w3.org/2000/svg';
  // power below this is measurement noise and shown as no flow
  const IDLE_W = 10;
  const STRING_Y = { 1: [296], 2: [218, 374], 3: [140, 296, 451], 4: [95, 225, 360, 495] };

  let target = null;
  let text = {};
  let parts = {};
  let layout = '';

  function add(parent, tag, attributes, content) {
    const node = document.createElementNS(SVG, tag);
    for (const name in attributes) { node.setAttribute(name, attributes[name]); }
    if (content !== undefined) { node.textContent = content; }
    parent.appendChild(node);
    return node;
  }

  function label(parent, x, y, content, cls) {
    return add(parent, 'text', { x: x, y: y, class: cls || '' }, content);
  }

  function line(parent, id, kind, d) {
    parts[id] = add(parent, 'path', { d: d, class: 'line ' + kind });
  }

  function value(parent, id, x, y, cls) {
    parts[id] = label(parent, x, y, '', cls === undefined ? 'value' : cls);
  }

  function panel(parent, id, y, name) {
    const group = add(parent, 'g', {});
    parts[id] = group;
    add(group, 'path', {
      class: 'icon',
      d: `M136,${y - 39} H233 L213,${y + 38} H116 Z M126,${y} H223 ` +
         `M168,${y - 39} L148,${y + 38} M201,${y - 39} L181,${y + 38}`
    });
    label(group, 174, y + 70, name);
    value(group, id + '_power', 333, y - 18);
    value(group, id + '_voltage', 333, y + 34, '');
  }

  function drawStrings(svg, count) {
    STRING_Y[count].forEach(function (y, i) {
      line(svg, `pv${i}_line`, 'pv', y === 296 ? 'M229,296 H434' : `M229,${y} H434 V296`);
      panel(svg, `pv${i}`, y, `${text.string} ${i + 1}`);
    });
  }

  function drawInverter(svg) {
    line(svg, 'pv_line', 'pv', 'M434,296 H691');
    value(svg, 'pv_power', 563, 274);
    label(svg, 563, 330, text.pv_total);
    label(svg, 815, 196, text.inverter);
    add(svg, 'rect', { x: 693, y: 217, width: 243, height: 156, rx: 10, class: 'icon' });
    add(svg, 'path', { d: 'M695,371 L934,219', class: 'icon' });
    label(svg, 749, 282, '=', 'symbol');
    label(svg, 883, 341, '~', 'symbol');
    value(svg, 'inverter_power', 1057, 274);
    label(svg, 1057, 330, text.inverter_ac);
  }

  function drawGridAndHouse(svg) {
    line(svg, 'inverter_line', 'ac', 'M938,296 H1178');
    line(svg, 'grid_line', 'ac', 'M1178,296 V140 H1442');
    line(svg, 'house_line', 'ac', 'M1178,296 V391 H1442');

    value(svg, 'grid_power', 1490, 70);
    add(svg, 'circle', { cx: 1490, cy: 140, r: 45, class: 'icon' });
    add(svg, 'path', {
      class: 'icon',
      d: 'M1469,171 L1490,108 L1511,171 M1470,122 H1510 M1463,139 H1517'
    });
    value(svg, 'grid_label', 1490, 216, '');

    add(svg, 'path', { d: 'M1443,390 L1490,347 L1537,390 M1452,383 V434 H1528 V383', class: 'icon' });
    label(svg, 1490, 465, text.house);
    value(svg, 'house_power', 1640, 385);
    label(svg, 1640, 417, text.consumption);

    value(svg, 'energy_day', 1524, 580);
    label(svg, 1524, 612, text.energy_day);
    value(svg, 'energy_total', 1524, 666);
    label(svg, 1524, 698, text.energy_total);
  }

  function drawBattery(svg, modules) {
    const count = Math.max(modules.length, 1);
    const step = 149;
    for (let i = 0; i < count; i++) {
      const x = 815 + (i - (count - 1) / 2) * step;
      line(svg, `batt${i}_line`, 'batt', x === 815 ? 'M815,376 V508' : `M815,376 V488 H${x} V508`);
      add(svg, 'path', { d: `M${x - 16},520 V510 H${x + 16} V520`, class: 'icon' });
      add(svg, 'rect', { x: x - 67, y: 520, width: 134, height: 148, rx: 9, class: 'icon' });
      if (modules.length) {
        value(svg, `module${i}_voltage`, x, 553);
        value(svg, `module${i}_soc`, x, 584, '');
        value(svg, `module${i}_temp`, x, 616, '');
        value(svg, `module${i}_cells`, x, 650, '');
        label(svg, x, 699, `${text.module} ${modules[i].number}`);
      }
    }
    value(svg, 'battery_soc', 790, 426, 'value end');
    label(svg, 790, 458, text.soc, 'end');
    value(svg, 'battery_power', 840, 426, 'value start');
    value(svg, 'battery_label', 840, 458, 'start');
    value(svg, 'battery_voltage', 1040, 434, '');
    value(svg, 'battery_temperature', 1143, 434, '');
  }

  function draw(data) {
    target.textContent = '';
    parts = {};
    const svg = add(target, 'svg', { viewBox: '60 30 1680 690', role: 'img', 'aria-label': text.title });
    drawStrings(svg, data.strings.length);
    drawInverter(svg);
    drawGridAndHouse(svg);
    drawBattery(svg, data.modules);
  }

  function known(v) { return v !== null && v !== undefined && v !== ''; }

  function format(v, digits, unit, grouping) {
    if (!known(v)) { return '–'; }
    const number = Number(v).toLocaleString(text.locale, {
      minimumFractionDigits: digits, maximumFractionDigits: digits, useGrouping: !!grouping
    });
    return unit ? `${number} ${unit}` : number;
  }

  function watts(v) { return format(known(v) ? Math.abs(v) : v, 0, 'W'); }

  function range(min, max, digits, unit) {
    if (!known(min) || !known(max)) { return '–'; }
    return `${format(min, digits)}–${format(max, digits)} ${unit}`;
  }

  function set(id, content) {
    if (parts[id]) { parts[id].textContent = content; }
  }

  // reverse: the flow runs against the direction the line is drawn in
  function flow(id, power, reverse) {
    const active = known(power) && Math.abs(power) >= IDLE_W;
    parts[id].classList.toggle('active', active);
    parts[id].classList.toggle('reverse', active && reverse);
  }

  function updateStrings(strings) {
    strings.forEach(function (string, i) {
      set(`pv${i}_power`, watts(string.power));
      set(`pv${i}_voltage`, format(string.voltage, 0, 'V'));
      flow(`pv${i}_line`, string.power, false);
      parts[`pv${i}`].classList.toggle('idle', !(string.voltage >= 1 || string.power >= IDLE_W));
    });
  }

  function updateGrid(power) {
    const active = known(power) && Math.abs(power) >= IDLE_W;
    set('grid_power', watts(power));
    set('grid_label', !active ? text.grid : power > 0 ? text.grid_export : text.grid_import);
    flow('grid_line', power, power < 0);
  }

  function updateBattery(data) {
    const power = data.battery_power;
    const active = known(power) && Math.abs(power) >= IDLE_W;
    set('battery_power', watts(power));
    set('battery_label', !active ? text.battery : power > 0 ? text.discharging : text.charging);
    set('battery_soc', format(data.battery_soc, 0, '%'));
    set('battery_voltage', format(data.battery_voltage, 0, 'V'));
    set('battery_temperature', format(data.battery_temperature, 1, '°C'));
    for (let i = 0; i < Math.max(data.modules.length, 1); i++) {
      // drawn from the inverter to the battery, which is the charging direction
      flow(`batt${i}_line`, power, power > 0);
    }
    data.modules.forEach(function (module, i) {
      const volt = function (millivolt) { return known(millivolt) ? millivolt / 1000 : millivolt; };
      set(`module${i}_voltage`, format(module.voltage, 1, 'V'));
      set(`module${i}_soc`, format(module.soc, 1, '%'));
      set(`module${i}_temp`, range(module.temp_min, module.temp_max, 0, '°C'));
      set(`module${i}_cells`, range(volt(module.cell_min), volt(module.cell_max), 2, 'V'));
    });
  }

  function update(data) {
    if (!target || !data || !STRING_Y[data.strings.length]) { return; }
    const current = data.strings.length + ':' + data.modules.map(function (m) { return m.number; }).join(',');
    // redraw only on a changed layout, a redraw restarts the animation
    if (current !== layout) {
      layout = current;
      draw(data);
    }
    updateStrings(data.strings);
    set('pv_power', watts(data.pv_power));
    flow('pv_line', data.pv_power, false);
    set('inverter_power', watts(data.inverter_power));
    flow('inverter_line', data.inverter_power, data.inverter_power < 0);
    updateGrid(data.grid_power);
    set('house_power', watts(data.house_power));
    flow('house_line', data.house_power, false);
    updateBattery(data);
    set('energy_day', format(data.energy_day, 1, 'kWh', true));
    set('energy_total', format(data.energy_total, 0, 'kWh', true));
  }

  function init(element, labels, data) {
    target = element;
    text = labels;
    layout = '';
    update(data);
  }

  return { init: init, update: update };
})();
