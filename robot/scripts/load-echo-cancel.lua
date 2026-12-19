-- WirePlumber script to load the PipeWire echo-cancel module
-- This script loads the PipeWire module-echo-cancel and creates an echo-cancel node

log = Log.open_topic("s-echo-cancel")

-- Load the echo-cancel module
core:load_module("libpipewire-module-echo-cancel", {
    -- Module arguments
    ["aec.method"] = "webrtc",
    ["aec.args"] = "analog_gain_control=0 digital_gain_control=1",
    ["capture.props"] = {
        ["media.class"] = "Audio/Source",
        ["node.name"] = "echo-cancel-capture",
        ["node.description"] = "Echo cancelled capture",
        ["audio.channels"] = 1,
        ["audio.position"] = "MONO",
    },
    ["playback.props"] = {
        ["media.class"] = "Audio/Sink",
        ["node.name"] = "echo-cancel-playback",
        ["node.description"] = "Echo cancelled playback",
    },
})

log:info("Loaded module-echo-cancel")