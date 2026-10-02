let ws = null;
let apiKey = localStorage.getItem('piebot_api_key') || 'piebot-default-token';
let speed = 50;

document.addEventListener('DOMContentLoaded', () => {
    setupWebSocket();
    setupControls();
    updateTelemetry();
    setInterval(updateTelemetry, 2000);
});

function setupWebSocket() {
    try {
        const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
        ws = new WebSocket(`${protocol}//${window.location.host}/ws/telemetry`);
        ws.onopen = () => {
            document.getElementById('conn-status').textContent = 'Connected';
            document.getElementById('conn-status').className = 'status online';
        };
        ws.onclose = () => {
            document.getElementById('conn-status').textContent = 'Offline';
            document.getElementById('conn-status').className = 'status offline';
            setTimeout(setupWebSocket, 5000);
        };
        ws.onmessage = (event) => {
            const data = JSON.parse(event.data);
            updateUI(data);
        };
    } catch (e) {
        console.error('WS setup failed', e);
    }
}

function updateUI(data) {
    if (!data) return;
    
    // Battery
    if (data.battery_volts !== undefined) {
        document.getElementById('battery').textContent = `Battery: ${data.battery_volts.toFixed(2)} V`;
    }
    if (data.charging !== undefined) {
        document.getElementById('charging').textContent = `Charging: ${data.charging ? 'Yes' : 'No'}`;
    }
    
    // Status
    if (data.wifi !== undefined) {
        document.getElementById('wifi').textContent = `WiFi: ${data.wifi}`;
    }
    if (data.esp32_connected !== undefined) {
        document.getElementById('esp32-status').textContent = `ESP32: ${data.esp32_connected ? 'OK' : 'ERR'}`;
    }
    if (data.ai_status) {
        document.getElementById('ai-status').textContent = `AI: ${data.ai_status}`;
    }
    if (data.ollama_status) {
        document.getElementById('ollama-status').textContent = `Ollama: ${data.ollama_status}`;
    }
    if (data.temperature !== undefined) {
        document.getElementById('temp').textContent = `Temp: ${data.temperature.toFixed(1)} °C`;
    }
    if (data.cpu_percent !== undefined) {
        document.getElementById('cpu').textContent = `CPU: ${data.cpu_percent.toFixed(0)} %`;
    }
    if (data.ram_percent !== undefined) {
        document.getElementById('ram').textContent = `RAM: ${data.ram_percent.toFixed(0)} %`;
    }
    
    // Mission/Navigation
    if (data.current_mission) {
        document.getElementById('current-mission').textContent = data.current_mission;
    }
    if (data.navigation_state) {
        document.getElementById('nav-state').textContent = data.navigation_state;
    }
    if (data.motor_state) {
        document.getElementById('motor-state').textContent = data.motor_state;
    }
    if (data.errors) {
        document.getElementById('errors').textContent = Array.isArray(data.errors) ? data.errors.join(', ') : data.errors;
    }
    
    // Sonar
    if (data.sonar) {
        if (data.sonar.front_left !== undefined && data.sonar.front_left !== null) {
            document.getElementById('sonar-fl').textContent = data.sonar.front_left.toFixed(0);
        }
        if (data.sonar.front_center !== undefined && data.sonar.front_center !== null) {
            document.getElementById('sonar-fc').textContent = data.sonar.front_center.toFixed(0);
        }
        if (data.sonar.front_right !== undefined && data.sonar.front_right !== null) {
            document.getElementById('sonar-fr').textContent = data.sonar.front_right.toFixed(0);
        }
        if (data.sonar.rear !== undefined && data.sonar.rear !== null) {
            document.getElementById('sonar-rear').textContent = data.sonar.rear.toFixed(0);
        }
    }
}

async function updateTelemetry() {
    if (ws && ws.readyState === WebSocket.OPEN) return; // WS will handle it
    try {
        const res = await fetch('/api/telemetry', {
            headers: {'X-API-Key': apiKey}
        });
        if (res.ok) {
            const data = await res.json();
            updateUI(data);
        }
    } catch (e) {
        // ignore
    }
}

async function sendCommand(text) {
    try {
        const res = await fetch('/api/command', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-API-Key': apiKey
            },
            body: JSON.stringify({text})
        });
        if (!res.ok) {
            console.error('Command failed');
        }
    } catch (e) {
        console.error(e);
    }
}

function setupControls() {
    document.getElementById('estop').addEventListener('click', async () => {
        if (confirm('EMERGENCY STOP - Are you sure?')) {
            try {
                await fetch('/api/estop', {
                    method: 'POST',
                    headers: {'X-API-Key': apiKey}
                });
                sendCommand('stop');
            } catch (e) {}
        }
    });
    
    document.getElementById('forward').addEventListener('click', () => sendCommand(`move forward`));
    document.getElementById('reverse').addEventListener('click', () => sendCommand(`move backward`));
    document.getElementById('left').addEventListener('click', () => sendCommand(`turn left`));
    document.getElementById('right').addEventListener('click', () => sendCommand(`turn right`));
    document.getElementById('stop').addEventListener('click', () => sendCommand('stop'));
    
    const speedSlider = document.getElementById('speed');
    speedSlider.addEventListener('input', (e) => {
        speed = e.target.value;
        document.getElementById('speed-val').textContent = `${speed}%`;
    });
}
