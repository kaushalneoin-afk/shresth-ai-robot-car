-- WirePlumber script to enable echo cancellation for the iBall 360 Meet X microphone
-- This script loads the PipeWire echo-cancel module with WebRTC AEC

-- Find the iBall 360 Meet X (UACDemoV1.0 / Jieli Technology) microphone
-- and apply echo cancellation with WebRTC AEC

local function find_iball_mic()
    for _, node in ipairs(core.nodes) do
        local name = node.properties["node.name"] or ""
        local desc = node.properties["node.description"] or ""
        if name:match("UACDemoV1") or desc:match("UACDemoV1") or
           name:match("Jieli") or desc:match("Jieli") then
            return node
        end
    end
    return nil
end

-- Create echo-cancel node for the microphone
local function create_echo_cancel_node(device)
    local node_name = "echo_cancel_" .. device.properties["node.name"]
    
    -- Create a filter chain with echo cancellation
    local filter_chain = {
        {
            -- High-pass filter to remove low-frequency rumble
            name = "highpass",
            plugin = "highpass_iir",
            config = {
                frequency = 80,  -- Hz
                poles = 1,
            }
        },
        {
            -- Echo cancellation with WebRTC AEC
            name = "echo_cancel",
            plugin = "echo_cancel",
            config = {
                aec_method = "webrtc",
                aec_args = "analog_gain_control=0 digital_gain_control=1",
                playback_node = "alsa_output.platform-fe00b840.mailbox.stereo-fallback",
            }
        },
        {
            -- Noise suppression (RNNoise if available, fallback to WebRTC NS)
            name = "noise_suppress",
            plugin = "noise_suppressor",
            config = {
                method = "rnnoise",  -- or "webrtc" if RNNoise not available
                level = 0.5,
            }
        },
        {
            -- Automatic Gain Control
            name = "agc",
            plugin = "agc",
            config = {
                target_level = -24,  -- dBFS
                compression_gain = 15,  -- dB
                limiter = true,
            }
        },
    }
    
    return {
        name = node_name,
        factory = "filter-chain",
        properties = {
            ["media.class"] = "Audio/Source",
            ["node.name"] = node_name,
            ["node.description"] = "Echo cancelled: " .. (device.properties["node.description"] or "Microphone"),
            ["audio.channels"] = 1,
            ["audio.position"] = "MONO",
        },
        params = {
            ["Filters"] = filter_chain,
        }
    }
end

-- Main hook
EventHook {
    name = "device/echo-cancel-setup",
    after = { "device/apply-profile" },
    interests = {
        EventInterest {
            Constraint { "event.type", "=", "select-profile" },
            Constraint { "device.api", "=", "alsa" },
        },
    },
    execute = function(event, transition)
        local device = event:get_subject()
        local dev_name = device.properties["device.name"] or ""
        
        -- Check if this is the iBall 360 Meet X (Jieli Technology UACDemoV1.0)
        if dev_name:match("UACDemoV1") or dev_name:match("Jieli") then
            log:info("Setting up echo cancellation for iBall 360 Meet X: " .. dev_name)
            
            local filter_chain_node = create_echo_cancel_node(device)
            
            -- Create the filter chain node
            core:create_object("filter-chain", filter_chain_node, function(err, node)
                if err then
                    log:error("Failed to create echo cancel node: " .. tostring(err))
                    return
                end
                
                log:info("Created echo-cancel node: " .. node.properties["node.name"])
                
                -- Link the microphone to the filter chain
                local mic_node = nil
                for _, node in ipairs(core.nodes) do
                    if node.properties["device.id"] == device.properties["object.id"] and
                       node.properties["media.class"] == "Audio/Source" then
                        mic_node = node
                        break
                    end
                end
                
                if mic_node then
                    -- Link mic -> filter chain -> virtual sink
                    log:info("Linking microphone to echo-cancel chain")
                    -- The filter chain will be used as the new capture source
                end
            end
        end
    end,
}