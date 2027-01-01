// Display Bridge: lets your laptop draw on the OLED and write on the LCD over USB.
// Use it with:  mirror.py (live webcam on the OLED)  and  draw_pad.py (draw + type from the laptop)
//
// Wiring: same as before (OLED + LCD on SDA G21 / SCL G22).
// Libraries: Adafruit SSD1306, Adafruit GFX, LiquidCrystal I2C
// Close the Arduino Serial Monitor before running the Python scripts.
//
// Messages from the laptop:
//   'F' + 1024 bytes  -> one full OLED picture (128x64, 1 bit per pixel, row by row)
//   'L' + '0' or '1' + text + '\n'  -> text on LCD row 0 or 1
//   'C'               -> clear both screens
// Messages TO the laptop (used by air_write.py):
//   "B11" = middle button pressed, "B10" = released (B0x = left G25, B1x = middle G26, B2x = right G27)

#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <LiquidCrystal_I2C.h>

const byte LCD_ADDRESS = 0;     // 0 = find automatically
const long BAUD = 921600;       // fast, so video fits through the USB cable

Adafruit_SSD1306 display(128, 64, &Wire, -1);
LiquidCrystal_I2C* lcd = nullptr;
uint8_t frame[1024];
const int BTN_PINS[3] = {25, 26, 27};     // left, middle, right
bool btnDown[3] = {false, false, false};
unsigned long btnChanged[3] = {0, 0, 0};
char lcdCache[2][16];
unsigned long lastData = 0;
bool waitingShown = false;

bool setupDisplay() {
  Wire.begin(21, 22);
  Wire.setClock(400000);
  const byte addrs[2] = {0x3C, 0x3D};
  for (int i = 0; i < 2; i++) {
    Wire.beginTransmission(addrs[i]);
    if (Wire.endTransmission() == 0 && display.begin(SSD1306_SWITCHCAPVCC, addrs[i])) return true;
  }
  return false;
}

void setupLCD() {
  byte found = LCD_ADDRESS;
  for (byte a = 0x20; !found && a <= 0x3F; a++) {
    if (a > 0x27 && a < 0x38) continue;
    if (a == 0x3C || a == 0x3D) continue;
    Wire.beginTransmission(a);
    if (Wire.endTransmission() == 0) found = a;
  }
  if (!found) return;
  lcd = new LiquidCrystal_I2C(found, 16, 2);
  lcd->init();
  lcd->backlight();
  lcd->clear();
}

// write one LCD row, only the characters that changed
void lcdRow(int r, const char* s) {
  if (!lcd) return;
  int n = strlen(s);
  int last = -2;
  for (int c = 0; c < 16; c++) {
    char ch = c < n ? s[c] : ' ';
    if (ch < 32 || ch > 126) ch = ' ';
    if (ch != lcdCache[r][c]) {
      if (c != last + 1) lcd->setCursor(c, r);
      lcd->write((uint8_t)ch);
      lcdCache[r][c] = ch;
      last = c;
    }
  }
}

void showWaiting() {
  display.clearDisplay();
  display.setTextSize(1);
  display.setTextColor(SSD1306_WHITE);
  display.setCursor(10, 22);
  display.print("Waiting for PC...");
  display.setCursor(10, 36);
  display.print("run a .py script");
  display.display();
  lcdRow(0, "Display Bridge");
  lcdRow(1, "Waiting for PC");
}

void setup() {
  Serial.setRxBufferSize(4096);      // room for a few pictures
  Serial.begin(BAUD);
  Serial.setTimeout(200);
  for (int i = 0; i < 3; i++) pinMode(BTN_PINS[i], INPUT_PULLUP);
  setupDisplay();
  setupLCD();
  memset(lcdCache, ' ', sizeof(lcdCache));
  showWaiting();
  waitingShown = true;
}

void reportButtons() {
  for (int i = 0; i < 3; i++) {
    bool d = digitalRead(BTN_PINS[i]) == LOW;
    if (d != btnDown[i] && millis() - btnChanged[i] > 30) {   // 30 ms debounce
      btnDown[i] = d;
      btnChanged[i] = millis();
      Serial.printf("B%d%d\n", i, d ? 1 : 0);
    }
  }
}

void loop() {
  reportButtons();
  if (Serial.available()) {
    int c = Serial.read();
    if (c == 'F') {                                   // a whole OLED picture
      if (Serial.readBytes(frame, sizeof(frame)) == sizeof(frame)) {
        display.clearDisplay();
        display.drawBitmap(0, 0, frame, 128, 64, SSD1306_WHITE);
        display.display();
        lastData = millis();
        waitingShown = false;
      }
    } else if (c == 'L') {                            // LCD text
      char buf[40];
      size_t n = Serial.readBytesUntil('\n', buf, sizeof(buf) - 1);
      buf[n] = 0;
      if (n >= 1 && (buf[0] == '0' || buf[0] == '1')) lcdRow(buf[0] - '0', buf + 1);
      lastData = millis();
      waitingShown = false;
    } else if (c == 'C') {                            // clear
      display.clearDisplay();
      display.display();
      lcdRow(0, "");
      lcdRow(1, "");
      lastData = millis();
      waitingShown = false;
    }
  }
  if (!waitingShown && millis() - lastData > 4000) {  // laptop stopped sending
    showWaiting();
    waitingShown = true;
  }
}
