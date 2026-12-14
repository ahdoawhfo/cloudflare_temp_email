// Mirrors the Worker's localized UserTokenExpiredMsg responses.
const userTokenExpiredMessages = new Set([
    'انتهت صلاحية رمزك. سجّل الدخول مجددًا',
    'Ihr Token ist abgelaufen. Melden Sie sich erneut an',
    'Your token has expired, please login again',
    'Tu token ha caducado. Vuelve a iniciar sesión',
    "Votre jeton a expiré, s'il vous plaît vous connecter à nouveau",
    'Il gettone è scaduto, si prega di effettuare nuovamente il login',
    'トークンの有効期限が切れました。再度ログインしてください',
    'Seu token expirou. Entre novamente',
    'Ваш токен истек, пожалуйста, войдите снова',
    '您的令牌已過期, 請重新登入',
    '您的令牌已过期, 请重新登录',
]);

export const ErrorCode = {
    INTERNAL_SERVER_ERROR: 'INTERNAL_SERVER_ERROR',
    AUTH_SITE_PASSWORD_INVALID: 'AUTH_SITE_PASSWORD_INVALID',
    AUTH_ADMIN_CREDENTIAL_INVALID: 'AUTH_ADMIN_CREDENTIAL_INVALID',
    AUTH_USER_ACCESS_TOKEN_EXPIRED: 'AUTH_USER_ACCESS_TOKEN_EXPIRED',

    isSiteAuthError: (response) => response.status === 401
        && response.data?.code === ErrorCode.AUTH_SITE_PASSWORD_INVALID,

    isUserTokenError: (response) => response.status === 401
        && userTokenExpiredMessages.has(response.data),

    isUserAccessTokenError: (response) => response.status === 401
        && response.data?.code === ErrorCode.AUTH_USER_ACCESS_TOKEN_EXPIRED,

    isAdminAuthError: (response) => response.status === 401
        && response.data?.code === ErrorCode.AUTH_ADMIN_CREDENTIAL_INVALID,
};
