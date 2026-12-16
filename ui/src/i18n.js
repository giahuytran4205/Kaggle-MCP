import i18n from "i18next";
import { initReactI18next } from "react-i18next";
import vi from "./vi.json";

i18n.on("languageChanged", (language) => {
  document.documentElement.lang = language;
  localStorage.language = language;
});
i18n.use(initReactI18next).init({
  resources: { en: { translation: {} }, vi: { translation: vi } },
  lng: localStorage.language === "vi" ? "vi" : "en",
  fallbackLng: "en",
  keySeparator: false,
  nsSeparator: false,
  interpolation: { escapeValue: false },
});
export default i18n;
