#include <WiFi.h>
#include <WebServer.h>
#include <DHT.h>
#include <PubSubClient.h>
#include <cstring>
#include <esp_system.h>

constexpr uint8_t RELAY_PIN = 6;
constexpr uint8_t RELAY_ON = LOW;
constexpr uint8_t RELAY_OFF = HIGH;
constexpr unsigned long RELAY_MAX_MS = 10000;
const char* RELAY_SET = "lab/group9/devices/esp32s3/relay/set";
const char* RELAY_STATUS = "lab/group9/devices/esp32s3/relay/status";
bool relayOn = false;
unsigned long relayStartedMs = 0;
unsigned long lastRelayReportMs = 0;
uint32_t relaySession = 0;

// Wi-Fi: giữ thông tin mạng đang dùng trên máy tính.
const char* WIFI_SSID = "YOUR_SSID";
const char* WIFI_PASS = "YOUR_PASSWORD";

// Mosquitto chạy trên máy tính. Đổi IP nếu địa chỉ LAN của máy tính thay đổi.
const char* MQTT_BROKER = "YOUR_IP";
constexpr uint16_t MQTT_PORT = 1883;
const char* MQTT_TOPIC = "lab/group9/sensors";

// Chân cảm biến
constexpr uint8_t DHT_PIN = 4;
constexpr uint8_t WATER_PIN = 1;  // GPIO1 = ADC1_CH0 trên ESP32-S3
constexpr uint8_t SOIL_PIN = 5;  // GPIO5 = ADC1_CH4
#define DHT_TYPE DHT11

// DHT11 đọc ổn định hơn với khoảng cách 2 giây.
constexpr unsigned long SENSOR_INTERVAL_MS = 2000;
constexpr unsigned long MQTT_RETRY_INTERVAL_MS = 5000;

DHT dht(DHT_PIN, DHT_TYPE);
WebServer server(80);
WiFiClient wifiClient;
PubSubClient mqttClient(wifiClient);

float temperatureC = NAN;
float humidity = NAN;
int waterRaw = 0;
int soilRaw = 0;
unsigned long lastReadMs = 0;
unsigned long lastMqttAttemptMs = 0;

String jsonData() {
  String json = "{";
  json += "\"temperature_c\":";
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
  char message[64];
  snprintf(message, sizeof(message), "{\"state\":\"%s\",\"session\":\"%08lx\"}",
           relayOn ? "ON" : "OFF", (unsigned long)relaySession);
  mqttClient.publish(RELAY_STATUS, message, false);
}

void setRelay(bool on) {
  if (on && relayOn) return; // Không gia hạn khi nhận ON lặp lại.
  digitalWrite(RELAY_PIN, on ? RELAY_ON : RELAY_OFF);
  relayOn = on;
  if (on) relayStartedMs = millis();
  reportRelay();
}

void onMqttMessage(char* topic, byte* payload, unsigned int length) {
  if (strcmp(topic, RELAY_SET) != 0 || length >= 64) return;
  char message[64], onCommand[32], offCommand[32];
  memcpy(message, payload, length);
  message[length] = '\0';
  snprintf(onCommand, sizeof(onCommand), "ON:%08lx", (unsigned long)relaySession);
  snprintf(offCommand, sizeof(offCommand), "OFF:%08lx", (unsigned long)relaySession);
  if (strcmp(message, onCommand) == 0) setRelay(true);
  else if (strcmp(message, offCommand) == 0) setRelay(false);
}

void publishSensorData() {
  // Backend hiện tại chuyển hai trường DHT sang float, vì vậy chỉ publish
  // khi DHT11 trả về số hợp lệ (không gửi null cho backend).
  if (!mqttClient.connected() || isnan(temperatureC) || isnan(humidity)) {
    return;
  }

  String payload = jsonData();
  if (mqttClient.publish(MQTT_TOPIC, payload.c_str())) {
    Serial.print("MQTT published: ");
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

  // JSON trên Serial; khi DHT lỗi, giá trị lỗi được biểu diễn bằng null.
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

  if (mqttClient.connect("ESP32S3_Group9_Sensors")) {
    Serial.println("MQTT connected");
    relaySession = esp_random();
    mqttClient.subscribe(RELAY_SET);
    reportRelay();
    publishSensorData();  // Gửi mẫu mới nhất sau khi kết nối lại.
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
  mqttClient.setCallback(onMqttMessage);
  mqttClient.setServer(MQTT_BROKER, MQTT_PORT);
  dht.begin();
  analogReadResolution(12);
  analogSetPinAttenuation(WATER_PIN, ADC_11db);
  analogSetPinAttenuation(SOIL_PIN, ADC_11db);

  WiFi.mode(WIFI_STA);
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
    Serial.print("JSON: http://");
    Serial.print(WiFi.localIP());
    Serial.println("/json");

    server.on("/", handleRoot);
    server.on("/json", handleJson);
    server.begin();

    mqttClient.setServer(MQTT_BROKER, MQTT_PORT);
    mqttClient.setBufferSize(256);
  } else {
    Serial.println("Wi-Fi unavailable; JSON remains available in Serial Monitor.");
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
  }

  if (millis() - lastReadMs >= SENSOR_INTERVAL_MS) {
    lastReadMs = millis();
    readSensors();
  }
}
