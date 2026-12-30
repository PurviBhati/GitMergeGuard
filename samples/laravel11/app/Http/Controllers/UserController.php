<?php

namespace App\Http\Controllers;

use App\Http\Resources\UserResource;
use App\Models\Supplier;
use App\Models\User;

class UserController extends Controller
{
    public function show(User $user)
    {
        return view('users.show', ['user' => $user]);
    }

    public function summary(int $id)
    {
        $user = User::findOrFail($id);

        return response()->json([
            'order_count' => count($user->orders),
            'revenue' => $user->orders->sum('total'),
        ]);
    }

    public function api(User $user)
    {
        return new UserResource($user->load('orders'));
    }

    public function supplier(Supplier $supplier)
    {
        return $supplier->orders->pluck('total');
    }
}
