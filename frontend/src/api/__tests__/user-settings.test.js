// @vitest-environment jsdom

import { beforeEach, expect, it, vi } from 'vitest';
import { nextTick } from 'vue';
import { api } from '../index';
import { useGlobalState } from '../../store';

const { request } = vi.hoisted(() => ({ request: vi.fn() }));
vi.mock('axios', async (importOriginal) => ({
    ...await importOriginal(),
    default: { create: () => ({ request }) },
}));
vi.mock('../../utils/fingerprint', () => ({
    getFingerprint: async () => 'test-fingerprint',
}));

const state = useGlobalState();
const message = { error: vi.fn() };
const expiredSession = {
    status: 401,
    data: 'Your token has expired, please login again',
};

beforeEach(async () => {
    request.mockReset();
    message.error.mockReset();
    state.clearUserSession();
    state.userSettings.value.fetched = false;
    state.openSettings.value.fetched = true;
    state.userJwt.value = 'saved-user-token';
    state.adminAuth.value = 'admin-password';
    state.jwt.value = 'mailbox-token';
    state.showAuth.value = false;
    await nextTick();
});

it.each([
    expiredSession.data,
    '您的令牌已过期, 请重新登录',
    'Ihr Token ist abgelaufen. Melden Sie sich erneut an',
])(
    'silently drops a rejected user session (%s)',
    async (data) => {
        Object.assign(state.userSettings.value, {
            user_id: 1,
            user_email: 'user@example.com',
            is_admin: true,
            access_token: 'user-role-token',
        });
        request.mockResolvedValueOnce({ status: 401, data });

        await api.getUserSettings(message);
        await nextTick();
        await api.getUserSettings(message);

        expect(request).toHaveBeenCalledTimes(1);
        expect(message.error).not.toHaveBeenCalled();
        expect(localStorage.getItem('userJwt') || '').toBe('');
        expect(state.userSettings.value).toMatchObject({
            fetched: true,
            user_id: 0,
            user_email: '',
            is_admin: false,
            access_token: null,
        });
        expect(state.showUserMailboxes.value).toBe(false);
        expect(state.adminAuth.value).toBe('admin-password');
        expect(state.jwt.value).toBe('mailbox-token');
    },
);

it.each([
    { status: 401, data: { code: 'AUTH_SITE_PASSWORD_INVALID', message: 'Site password required' }, showAuth: true },
    { status: 401, data: 'Unauthorized', showAuth: false },
    { status: 500, data: 'Server error', showAuth: false },
])('preserves the session for a different HTTP error ($status)', async ({ showAuth, ...response }) => {
    request.mockResolvedValueOnce(response);

    await api.getUserSettings(message);

    expect(state.userJwt.value).toBe('saved-user-token');
    expect(state.showAuth.value).toBe(showAuth);
    expect(message.error).toHaveBeenCalledOnce();
});

it('keeps a new session when an earlier settings request fails', async () => {
    request.mockImplementationOnce(async () => {
        state.userJwt.value = 'new-user-token';
        return expiredSession;
    });

    await api.getUserSettings(message);

    expect(state.userJwt.value).toBe('new-user-token');
    expect(message.error).not.toHaveBeenCalled();
});

it('shows linked mailboxes after settings confirm the user and saves a verified renewal', async () => {
    request.mockResolvedValueOnce({ status: 200, data: { user_id: 1, new_user_token: 'renewed-token' } });
    request.mockResolvedValueOnce({ status: 200, data: { user_id: 1 } });

    expect(state.showUserMailboxes.value).toBe(false);
    await api.getUserSettings(message);

    expect(request).toHaveBeenNthCalledWith(
        2,
        '/user_api/settings',
        expect.objectContaining({ headers: expect.objectContaining({ 'x-user-token': 'renewed-token' }) }),
    );
    expect(state.userSettings.value.fetched).toBe(true);
    expect(state.showUserMailboxes.value).toBe(true);
    expect(state.userJwt.value).toBe('renewed-token');
});
