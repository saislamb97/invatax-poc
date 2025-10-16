// admin_custom.js — Custom Django Admin Enhancements

document.addEventListener('DOMContentLoaded', () => {
    // ========================
    // 🔵 Logo Hover Effect
    // ========================
    const logoImg = document.querySelector('.sidebar-logo img');
    if (logoImg) {
        logoImg.addEventListener('mouseover', () => {
            logoImg.style.transform = 'rotate(5deg)';
        });
        logoImg.addEventListener('mouseout', () => {
            logoImg.style.transform = 'rotate(0deg)';
        });
    }

    // ========================
    // 🔥 Dynamic Favicon Loader
    // ========================
    try {
        // Get the current <script> tag
        const currentScript = document.currentScript || (() => {
            const scripts = document.getElementsByTagName('script');
            return scripts[scripts.length - 1];
        })();

        if (!currentScript?.src) return;

        // Trim "/js/admin_custom.js" to get STATIC_URL base
        const staticBase = currentScript.src.replace(/\/js\/admin_custom\.js.*$/, '');

        // Build the favicon path relative to static base
        const faviconUrl = `${staticBase}/img/favicon.ico`;

        // Find or create favicon link
        let faviconLink = document.querySelector("link[rel~='icon']");
        if (!faviconLink) {
            faviconLink = document.createElement('link');
            faviconLink.rel = 'icon';
            document.head.appendChild(faviconLink);
        }

        faviconLink.type = 'image/x-icon';
        faviconLink.href = faviconUrl;
    } catch (err) {
        console.warn('[admin_custom.js] Favicon injection failed:', err);
    }
});
