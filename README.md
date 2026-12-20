<div align="center">

<p align="center"><img src="assets/pomp-net-mohammad-emblem.svg" alt="POMP NET MOHAMMAD original emblem with red heartbeat" width="300"></p>

<p align="center"><strong>POMP NET MOHAMMAD ❤️</strong></p>
<p align="center"><img src="assets/heartbeat.svg" alt="Animated red POMP NET heartbeat" width="100%"></p>

# POMP NET MOHAMMAD
### POMP NET MOHAMMAD
**پنل اختصاصی مدیریت سرویس**

قدرت ساخت، آزادی انتخاب، کنترل در دستان تو

[![POMP NET CI](https://img.shields.io/github/actions/workflow/status/PompNetMohammadOfficial/Panel_Technamooz_VPN/ci.yml?branch=main&style=for-the-badge&logo=github&logoColor=white&label=BUILD&color=8B35FF)](https://github.com/PompNetMohammadOfficial/Panel_Technamooz_VPN/actions)
[![License](https://img.shields.io/badge/BRAND-POMP%20NET-8B35FF?style=for-the-badge)](#هویت-محصول)
[![Theme](https://img.shields.io/badge/THEME-NEON%20PURPLE-5A1FB5?style=for-the-badge)](#طراحی-و-هویت-بصری)
[![Language](https://img.shields.io/badge/LANGUAGE-FA%20%2F%20EN-7136C9?style=for-the-badge)](#هویت-محصول)

[![شروع سریع](https://img.shields.io/badge/🚀_شروع_سریع-8B35FF?style=for-the-badge)](#نصب-و-اجرا)
[![امکانات](https://img.shields.io/badge/✨_امکانات-7136C9?style=for-the-badge)](#امکانات-موجود-در-کد)
[![گزارش باگ](https://img.shields.io/badge/🐞_گزارش_مشکل-24202E?style=for-the-badge)](../../issues)
[![وضعیت CI](https://img.shields.io/badge/⚙️_وضعیت_آزمون‌ها-8B35FF?style=for-the-badge)](../../actions)

</div>

---

## ✦ هویت محصول

| بخش | مشخصات |
|---|---|
| نام محصول | **POMP NET MOHAMMAD** |
| عنوان | **POMP NET MOHAMMAD** |
| تم | مشکی عمیق + بنفش نئونی + سطوح شیشه‌ای |
| رابط | فارسی و انگلیسی، واکنش‌گرا و RTL |
| اصل توسعه | حفظ هسته و مسیرهای موجود؛ تغییرات سازگار و محدود |

## ✦ طراحی و هویت بصری

- نشان یکپارچه و اختصاصی POMP NET MOHAMMAD با ضربان قلب قرمز در صفحه ورود و داشبورد استفاده می‌شود.
- دکمه‌های رنگی و نشان‌های وضعیت در README با Badgeهای قابل کلیک پیاده‌سازی شده‌اند.
- تم محصول بر پایه مشکی و بنفش نئونی است؛ بدون تغییر بی‌دلیل هسته پنل.
- لوگو به‌صورت دارایی SVG استاتیک از مسیر `/assets` سرو می‌شود؛ ساختار، چیدمان و منطق پنل حفظ شده‌اند.

## ✦ امکانات موجود در کد

- ورود و داشبورد مدیریت موجود پروژه
- ساخت و مدیریت کانفیگ‌های پشتیبانی‌شده در پیاده‌سازی فعلی
- لینک اشتراک تکی و گروهی
- خروجی‌های Clash Meta و Sing-box در مسیرهای پیاده‌سازی‌شده
- مدیریت اطلاعات سرویس مانند تاریخ انقضا، حجم و محدودیت‌ها در حدی که backend فعلی پشتیبانی می‌کند
- ربات تلگرام با محدودسازی دسترسی مدیران از طریق تنظیمات
- خروجی پشتیبان و خروجی لینک‌های فعال
- انتخاب برچسب VIP یا PREMIUM برای نام نمایشی کانفیگ
- نام تجاری POMP NET در رابط و خروجی‌های پشتیبانی‌شده

> انتخاب VIP/PREMIUM در حال حاضر نوع برچسب و metadata کانفیگ را تعیین می‌کند؛ به‌تنهایی حجم، سرعت یا سهمیه واقعی اضافه نمی‌کند. محدودیت واقعی وابسته به منطق و تنظیمات سرویس در backend است.

## ✦ لینک اشتراک

مسیرهای اشتراک موجود پروژه حفظ شده‌اند؛ از جمله:

- `/sub/{UUID}`
- `/sub-group/{uuid_key}`

پاسخ اشتراک و سازگاری آن با کلاینت‌ها به پیکربندی سرور، دامنه، TLS و نوع کانفیگ بستگی دارد. موفقیت CI به‌تنهایی اثبات نمی‌کند که لینک روی اینترنت یا در v2rayNG متصل می‌شود.

## ✦ قفل منو

دو ورودی «اخبار» و «شماره کارت» در رابط فعلی به‌صورت غیرفعال نمایش داده می‌شوند. این تغییر صرفاً مربوط به ناوبری UI است و APIها، داده‌ها و منطق اصلی پنل را حذف یا بازنویسی نمی‌کند.

## ✦ نصب و اجرا

نیازمندی‌ها: Python و وابستگی‌های ثبت‌شده در `requirements.txt`.

```bash
pip install -r requirements.txt
export ADMIN_USERNAME='your-admin'
export ADMIN_PASSWORD='use-a-long-random-password'
export SECRET_KEY='use-a-long-random-secret'
export DATA_DIR='/data'
uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}
```

### متغیرهای محیطی

| متغیر | کاربرد |
|---|---|
| `ADMIN_USERNAME` | نام کاربری مدیر |
| `ADMIN_PASSWORD` | رمز عبور قوی مدیر |
| `SECRET_KEY` | کلید ثابت و تصادفی برای نشست‌ها/داده‌های حساس |
| `DATA_DIR` | مسیر ذخیره‌سازی پایدار |
| `TELEGRAM_BOT_TOKEN` | توکن ربات تلگرام (اختیاری) |
| `TELEGRAM_ADMIN_IDS` | شناسه عددی مدیران مجاز، جداشده با کاما |
| `SUPPORT_URL` | نشانی واقعی پشتیبانی در هدر اشتراک |

**امنیت و نگهداری داده:** رمز مدیر، کلید محرمانه و توکن ربات را در Git ثبت نکنید. برای استقرار پایدار، مسیر داده را روی Volume دائمی قرار دهید و پیش از هر ارتقا از داده‌ها نسخه پشتیبان بگیرید.

## ✦ سازگاری و حفظ داده‌ها

برای جلوگیری از شکستن نصب‌های قبلی، نام‌های داخلی فایل state، فایل secret، کوکی نشست و کلیدهای ذخیره‌سازی مرورگر عمداً حفظ شده‌اند. این شناسه‌های داخلی، برند قابل مشاهده محصول نیستند؛ تغییر آن‌ها می‌تواند باعث از دست رفتن نشست‌ها یا دیده‌نشدن داده‌های قبلی شود.

هنگام به‌روزرسانی، فایل‌های داده و تنظیمات موجود را حذف نکنید و Volume قبلی را بدون تهیه نسخه پشتیبان جابه‌جا نکنید.

## ✦ آزمون و وضعیت انتشار

Workflow خودکار مخزن موارد زیر را بررسی می‌کند:

- نصب وابستگی‌ها
- کامپایل فایل‌های Python
- آزمون‌های واحد نام‌گذاری برند و قفل منو

سبز بودن CI فقط موفقیت این بررسی‌های نرم‌افزاری را نشان می‌دهد. برای اعلام آماده‌بودن عملیاتی، این موارد باید جداگانه روی محیط واقعی بررسی شوند:

1. اجرای برنامه روی سرور و بررسی لاگ‌های شروع و سلامت
2. بازشدن لینک اشتراک عمومی با HTTPS
3. واردکردن اشتراک در v2rayNG و برقراری اتصال واقعی
4. بررسی تمدید، انقضا، حجم و محدودیت‌ها با ترافیک آزمایشی

هیچ‌یک از موارد عملیاتی بالا صرفاً با تغییر README یا موفقیت CI تأیید نمی‌شود.

---

<div align="center">

**POMP NET MOHAMMAD**

*قدرت ساخت، آزادی انتخاب، کنترل در دستان تو*

</div>
