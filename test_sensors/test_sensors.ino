#include <WiFi.h>
#include <WebServer.h>
#include <DHT.h>
#include <PubSubClient.h>
#include <cstring>
#include <esp_system.h>

// Leave empty ("") on real ESP32s to auto-use the hardware MAC address.
// On Wokwi tabs, set a unique ID per tab (e.g. "WOKWI_01", "WOKWI_02").
const char* DEVICE_ID_OVERRIDE = "";

constexpr uint8_t RELAY_PIN = 6;
constexpr uint8_t RELAY_ON = LOW;
constexpr uint8_t RELAY_OFF = HIGH;
constexpr unsigned long RELAY_MAX_MS = 10000;

// Wi-Fi: on real ESP32 use your Wi-Fi/hotspot; on Wokwi use "Wokwi-GUEST" / ""
const char* WIFI_SSID = "iPhone";
const char* WIFI_PASS = "1234567890";

// Use "broker.hivemq.com" to connect IRL ESP32s + Wokwi ESP32s together,
// or your PC LAN IP for local Mosquitto.
const char* MQTT_BROKER = "broker.emqx.io";
constexpr uint16_t MQTT_PORT = 1883;

// Chân cảm biến
constexpr uint8_t DHT_PIN = 4;
constexpr uint8_t WATER_PIN = 1;  // GPIO1 = ADC1_CH0 trên ESP32-S3
constexpr uint8_t SOIL_PIN = 5;   // GPIO5 = ADC1_CH4
#define DHT_TYPE DHT11

// DHT11 đọc ổn định hơn với khoảng cách 2 giây.
constexpr unsigned long SENSOR_INTERVAL_MS = 2000;
constexpr unsigned long MQTT_RETRY_INTERVAL_MS = 5000;
constexpr unsigned long WIFI_RETRY_INTERVAL_MS = 10000;

DHT dht(DHT_PIN, DHT_TYPE);
WebServer server(80);
WiFiClient wifiClient;
PubSubClient mqttClient(wifiClient);

String deviceId = "";
String mqttClientId = "";
String sensorTopic = "";
String relaySetTopic = "";
String relayStatusTopic = "";

bool relayOn = false;
unsigned long relayStartedMs = 0;
unsigned long lastRelayReportMs = 0;
uint32_t relaySession = 0;

float temperatureC = NAN;
float humidity = NAN;
int waterRaw = 0;
int soilRaw = 0;
unsigned long lastReadMs = 0;
unsigned long lastMqttAttemptMs = 0;
unsigned long lastWifiAttemptMs = 0;

String jsonData() {
  String json = "{";
  json += "\"device_id\":\"" + deviceId + "\"";
  json += ",\"temperature_c\":";
  json += isnan(temperatureC) ? "null" : String(temperatureC, 1);
  json += ",\"humidity_percent\":";
  json += isnan(humidity) ? "null" : String(humidity, 1);
  json += ",\"water_level_raw\":" + String(waterRaw);
  json += ",\"soil_moisture_raw\":" + String(soilRaw);
  json += "}";
  return json;
}

void reportRelay() {
  if (!mqttClient.connected()) return;
  char message[96];
  snprintf(message, sizeof(message), "{\"device_id\":\"%s\",\"state\":\"%s\",\"session\":\"%08lx\"}",
           deviceId.c_str(), relayOn ? "ON" : "OFF", (unsigned long)relaySession);
  mqttClient.publish(relayStatusTopic.c_str(), message, false);
}

void setRelay(bool on) {
  if (on && relayOn) return; // Không gia hạn khi nhận ON lặp lại.
  digitalWrite(RELAY_PIN, on ? RELAY_ON : RELAY_OFF);
  relayOn = on;
  if (on) relayStartedMs = millis();
  reportRelay();
}

void onMqttMessage(char* topic, byte* payload, unsigned int length) {
  if (strcmp(topic, relaySetTopic.c_str()) != 0 || length >= 64) return;
  char message[64], onCommand[32], offCommand[32];
  memcpy(message, payload, length);
  message[length] = '\0';
  snprintf(onCommand, sizeof(onCommand), "ON:%08lx", (unsigned long)relaySession);
  snprintf(offCommand, sizeof(offCommand), "OFF:%08lx", (unsigned long)relaySession);
  if (strcmp(message, onCommand) == 0) setRelay(true);
  else if (strcmp(message, offCommand) == 0) setRelay(false);
}

void publishSensorData() {
  if (!mqttClient.connected() || isnan(temperatureC) || isnan(humidity)) {
    return;
  }

  String payload = jsonData();
  if (mqttClient.publish(sensorTopic.c_str(), payload.c_str())) {
    Serial.print("MQTT published [");
    Serial.print(sensorTopic);
    Serial.print("]: ");
    Serial.println(payload);
  } else {
    Serial.println("MQTT publish failed");
  }
}

void readSensors() {
  humidity = dht.readHumidity();
  temperatureC = dht.readTemperature();
  waterRaw = analogRead(WATER_PIN);
  soilRaw = analogRead(SOIL_PIN);

  Serial.println(jsonData());
  publishSensorData();
}

void handleRoot() {
  const char html[] PROGMEM = R"rawliteral(
<!doctype html>
<html lang="vi">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>ESP32 Sensor JSON</title>
</head>
<body>
  <pre id="data">Đang tải...</pre>
  <script>
    async function updateData() {
      try {
        const response = await fetch('/json');
        if (!response.ok) throw new Error('HTTP ' + response.status);
        const data = await response.json();
        document.getElementById('data').textContent = JSON.stringify(data, null, 2);
      } catch (error) {
        document.getElementById('data').textContent = JSON.stringify({error: error.message}, null, 2);
      }
    }
    updateData();
    setInterval(updateData, 1000);
  </script>
</body>
</html>
)rawliteral";

  server.send(200, "text/html; charset=utf-8", html);
}

void handleJson() {
  server.send(200, "application/json; charset=utf-8", jsonData());
}

void connectMqttIfNeeded() {
  if (WiFi.status() != WL_CONNECTED || mqttClient.connected()) {
    return;
  }

  const unsigned long now = millis();
  if (now - lastMqttAttemptMs < MQTT_RETRY_INTERVAL_MS) {
    return;
  }
  lastMqttAttemptMs = now;

  Serial.print("Connecting to MQTT broker ");
  Serial.print(MQTT_BROKER);
  Serial.print(":");
  Serial.println(MQTT_PORT);

  if (mqttClient.connect(mqttClientId.c_str())) {
    Serial.print("MQTT connected as ");
    Serial.println(mqttClientId);
    relaySession = esp_random();
    mqttClient.subscribe(relaySetTopic.c_str());
    reportRelay();
    publishSensorData();
  } else {
    Serial.print("MQTT connection failed, state=");
    Serial.println(mqttClient.state());
  }
}

void setup() {
  Serial.begin(115200);
  delay(500);

  digitalWrite(RELAY_PIN, RELAY_OFF);
  pinMode(RELAY_PIN, OUTPUT);
  dht.begin();
  analogReadResolution(12);
  analogSetPinAttenuation(WATER_PIN, ADC_11db);
  analogSetPinAttenuation(SOIL_PIN, ADC_11db);

  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);

  if (strlen(DEVICE_ID_OVERRIDE) > 0) {
    deviceId = String(DEVICE_ID_OVERRIDE);
  } else {
    uint64_t mac = ESP.getEfuseMac();
    char macBuf[13];
    snprintf(macBuf, sizeof(macBuf), "%04X%08X",
             (uint16_t)(mac >> 32), (uint32_t)(mac & 0xFFFFFFFF));
    deviceId = String(macBuf);
  }
  mqttClientId = "ESP32_" + deviceId;
  sensorTopic = "lab/group9/devices/" + deviceId + "/sensors";
  relaySetTopic = "lab/group9/devices/" + deviceId + "/relay/set";
  relayStatusTopic = "lab/group9/devices/" + deviceId + "/relay/status";

  Serial.print("Device ID: ");
  Serial.println(deviceId);
  Serial.print("Sensor topic: ");
  Serial.println(sensorTopic);
  Serial.print("Relay topic: ");
  Serial.println(relaySetTopic);

  mqttClient.setCallback(onMqttMessage);
  mqttClient.setServer(MQTT_BROKER, MQTT_PORT);
  mqttClient.setBufferSize(320);

  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.print("Connecting to Wi-Fi");
  unsigned long startMs = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - startMs < 20000) {
    delay(500);
    Serial.print(".");
  }
  Serial.println();

  if (WiFi.status() == WL_CONNECTED) {
    Serial.print("UI: http://");
    Serial.println(WiFi.localIP());
    server.on("/", handleRoot);
    server.on("/json", handleJson);
    server.begin();
  } else {
    Serial.println("Wi-Fi unavailable; will retry in background.");
  }

  readSensors();
  lastReadMs = millis();
}

void loop() {
  if (relayOn && (WiFi.status() != WL_CONNECTED || !mqttClient.connected() ||
                  millis() - relayStartedMs >= RELAY_MAX_MS)) {
    setRelay(false);
  }

  if (WiFi.status() == WL_CONNECTED) {
    server.handleClient();
    connectMqttIfNeeded();
    mqttClient.loop();
    if (millis() - lastRelayReportMs >= 3000) {
      lastRelayReportMs = millis();
      reportRelay();
    }
  } else if (millis() - lastWifiAttemptMs >= WIFI_RETRY_INTERVAL_MS) {
    lastWifiAttemptMs = millis();
    WiFi.reconnect();
  }

  if (millis() - lastReadMs >= SENSOR_INTERVAL_MS) {
    lastReadMs = millis();
    readSensors();
  }
}
