-- Keep the internal mic open: the codec power-up transient clips the first second of every recording.
table.insert(alsa_monitor.rules, {
  matches = {
    { { "node.name", "equals", "alsa_input.pci-0000_65_00.6.analog-stereo" } },
  },
  apply_properties = {
    ["session.suspend-timeout-seconds"] = 0,
  },
})
